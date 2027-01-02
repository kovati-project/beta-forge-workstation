"""
/api/models/* — Hugging Face search, discovery of models already on disk, and
registering one into the vLLM model directory.

The Hub is never contacted: httpx.AsyncClient is swapped for one on a
MockTransport. Filesystem roots are tmp_path. What this can NOT prove: the live
Hub's response shape (checked against https://huggingface.co/api/models by hand),
or what the vLLM containers really mount (test_slot_warnings.py reads that from
the compose file).
"""

import asyncio
import os
import types
from pathlib import Path

import httpx
import pytest

HF_SAMPLE = [
    {"id": "Qwen/Qwen2.5-7B-Instruct", "modelId": "Qwen/Qwen2.5-7B-Instruct",
     "downloads": 900, "likes": 50, "pipeline_tag": "text-generation",
     "tags": ["transformers", "safetensors"], "lastModified": "2025-01-01T00:00:00.000Z",
     "gated": False, "private": False},
    {"id": "bartowski/Qwen2.5-7B-Instruct-GGUF", "downloads": 300, "likes": 9,
     "pipeline_tag": "text-generation", "tags": ["gguf"], "gated": "manual"},
    {"downloads": 1},  # no id: dropped
]


@pytest.fixture
def models_api(api, monkeypatch, tmp_path):
    from api import models
    root = tmp_path / "data"
    monkeypatch.setattr(models, "MODELS_ROOT", root / "models")
    monkeypatch.setattr(models, "CHECKPOINTS_ROOT", root / "checkpoints")
    monkeypatch.setattr(models, "VLLM_MODEL_DIR", root / "models" / "vllm")
    monkeypatch.setattr(models, "ENV_FILE", api.env_file)
    for k in ("HF_TOKEN", "HUGGINGFACE_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    api.models = models
    api.root = root
    return api


@pytest.fixture
def hub(models_api, monkeypatch):
    """Route the endpoint's outbound httpx calls to a handler the test sets."""
    seen = []
    state = {"handler": lambda req: httpx.Response(200, json=HF_SAMPLE)}

    def handler(request):
        seen.append(request)
        return state["handler"](request)

    real = httpx.AsyncClient
    monkeypatch.setattr(models_api.models.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return state, seen


# ── HF search ────────────────────────────────────────────────────────────────

def test_search_proxies_the_hub_and_trims_results(models_api, hub):
    _, seen = hub
    r = models_api.client.get("/api/models/hf/search",
                              params={"q": "qwen", "task": "text-generation", "limit": 5})
    assert r.status_code == 200, r.text
    body = r.json()

    req = seen[0]
    assert req.url.host == "huggingface.co" and req.url.path == "/api/models"
    assert req.url.params["search"] == "qwen"
    assert req.url.params["filter"] == "text-generation"
    assert req.url.params["sort"] == "downloads"
    assert req.url.params["limit"] == "5"
    assert "authorization" not in req.headers

    assert body["count"] == 2
    first, gguf = body["results"]
    assert first["id"] == first["repo_id"] == "Qwen/Qwen2.5-7B-Instruct"
    assert set(first) >= {"id", "downloads", "likes", "pipeline_tag", "tags",
                          "lastModified", "gated"}
    assert first["gated"] is False and first["gguf"] is False
    assert first["suggested_name"] == "qwen2.5-7b-instruct"
    assert gguf["gated"] is True and gguf["gguf"] is True
    assert "private" not in first


def test_search_limit_default_and_maximum(models_api, hub):
    _, seen = hub
    assert models_api.client.get("/api/models/hf/search", params={"q": "x"}).status_code == 200
    r = models_api.client.get("/api/models/hf/search",
                              params={"q": "x", "limit": models_api.models.MAX_HF_SEARCH_RESULTS})
    assert r.status_code == 200, r.text
    assert [req.url.params["limit"] for req in seen] == ["20", "50"]


@pytest.mark.parametrize("limit, kind", [(51, "less_than_equal"), (500, "less_than_equal"),
                                         (0, "greater_than_equal"), (-1, "greater_than_equal")])
def test_search_limit_out_of_range_is_422_and_the_hub_is_not_asked(models_api, hub, limit, kind):
    """It was clamped to 1..50; now refused, as /api/traces does."""
    _, seen = hub
    r = models_api.client.get("/api/models/hf/search", params={"q": "x", "limit": limit})
    _out_of_range(r, "limit", kind)
    assert seen == []


def _out_of_range(r, param, kind):
    """422 in the API's error shape, naming the query parameter and the bound."""
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert detail["message"].startswith(f"{param}: ")
    [err] = detail["errors"]
    assert err["loc"] == ["query", param] and err["type"] == kind
    assert set(err) == {"loc", "msg", "type"}           # not the submitted value


def test_search_by_task_alone(models_api, hub):
    _, seen = hub
    r = models_api.client.get("/api/models/hf/search",
                              params={"task": "automatic-speech-recognition"})
    assert r.status_code == 200
    assert "search" not in seen[0].url.params


def test_search_needs_query_or_task(models_api, hub):
    r = models_api.client.get("/api/models/hf/search", params={"q": "  "})
    assert r.status_code == 400


def test_search_sends_token_from_env_file(models_api, hub):
    _, seen = hub
    models_api.env_file.write_text("HUGGINGFACE_TOKEN=hf_fromdotenv\n")
    models_api.client.get("/api/models/hf/search", params={"q": "llama"})
    assert seen[0].headers["authorization"] == "Bearer hf_fromdotenv"


def test_search_env_var_token_wins(models_api, hub, monkeypatch):
    _, seen = hub
    models_api.env_file.write_text("HUGGINGFACE_TOKEN=hf_fromdotenv\n")
    monkeypatch.setenv("HF_TOKEN", "hf_fromenv")
    models_api.client.get("/api/models/hf/search", params={"q": "llama"})
    assert seen[0].headers["authorization"] == "Bearer hf_fromenv"


def test_search_network_error_is_502(models_api, hub):
    state, _ = hub

    def boom(request):
        raise httpx.ConnectError("no route to host", request=request)
    state["handler"] = boom
    r = models_api.client.get("/api/models/hf/search", params={"q": "qwen"})
    assert r.status_code == 502
    assert "unreachable" in r.json()["detail"]["message"]


def test_search_upstream_error_is_502(models_api, hub):
    state, _ = hub
    state["handler"] = lambda req: httpx.Response(500, text="oops")
    r = models_api.client.get("/api/models/hf/search", params={"q": "qwen"})
    assert r.status_code == 502
    assert "HTTP 500" in r.json()["detail"]["message"]


def test_search_timeout_is_504(models_api, hub):
    state, _ = hub

    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)
    state["handler"] = slow
    r = models_api.client.get("/api/models/hf/search", params={"q": "qwen"})
    assert r.status_code == 504


# ── local discovery ──────────────────────────────────────────────────────────

def _touch(path: Path, size: int = 10):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def _layout(root: Path):
    m, c = root / "models", root / "checkpoints"
    _touch(m / "custom" / "my-llm" / "config.json")
    _touch(m / "custom" / "my-llm" / "model.safetensors", 1000)
    _touch(m / "gguf" / "tiny" / "tiny-q4.gguf")
    _touch(m / "comfyui" / "checkpoints" / "sdxl.safetensors")
    _touch(m / "whisper" / "README.md")                      # not a model
    _touch(m / "vllm" / "qwen" / "config.json")              # listed by /vllm/local
    _touch(m / "hf-cache" / "hub" / "x" / "config.json")     # cache: skipped
    _touch(c / "axolotl" / "run1" / "adapter_config.json")
    _touch(c / "axolotl" / "run1" / "checkpoint-500" / "adapter_config.json")
    _touch(c / "unsloth" / "merged" / "config.json")


def test_local_discovery(models_api):
    _layout(models_api.root)
    r = models_api.client.get("/api/models/local")
    assert r.status_code == 200
    by_name = {m["name"]: m for m in r.json()["models"]}

    assert set(by_name) == {"custom-my-llm", "gguf-tiny", "comfyui-checkpoints",
                            "axolotl-run1", "unsloth-merged"}
    assert by_name["custom-my-llm"]["format"] == "hf"
    assert by_name["custom-my-llm"]["registerable"] is True
    assert by_name["gguf-tiny"]["format"] == "gguf"
    assert by_name["comfyui-checkpoints"]["format"] == "safetensors"
    assert by_name["axolotl-run1"]["format"] == "adapter"
    assert by_name["axolotl-run1"]["registerable"] is False
    assert by_name["unsloth-merged"]["root"] == str(models_api.root / "checkpoints")
    assert by_name["unsloth-merged"]["registered_as"] is None


def test_local_discovery_with_missing_roots(models_api):
    r = models_api.client.get("/api/models/local")
    assert r.status_code == 200 and r.json()["models"] == []


def test_rescan_sees_models_added_out_of_band(models_api):
    assert models_api.client.get("/api/models/local").json()["models"] == []
    _touch(models_api.root / "checkpoints" / "manual" / "config.json")
    names = [m["name"] for m in models_api.client.get("/api/models/local").json()["models"]]
    assert names == ["manual"]


# ── register ─────────────────────────────────────────────────────────────────

# `symlinks` (skip where symlinks cannot be created) is in conftest.py.


def test_register_links_checkpoint_into_vllm_dir(models_api, symlinks):
    _layout(models_api.root)
    src = models_api.root / "checkpoints" / "unsloth" / "merged"
    r = models_api.client.post("/api/models/local/register",
                               json={"path": str(src), "name": "my-finetune"})
    assert r.status_code == 200, r.text

    link = models_api.models.VLLM_MODEL_DIR / "my-finetune"
    assert link.is_symlink() and Path(os.readlink(link)).is_absolute()
    assert link.resolve() == src.resolve()

    vllm = models_api.client.get("/api/models/vllm/local").json()
    entry = {m["name"]: m for m in vllm["models"]}["my-finetune"]
    assert entry["registered_from"] == str(src.resolve())

    local = {m["name"]: m for m in models_api.client.get("/api/models/local").json()["models"]}
    assert local["unsloth-merged"]["registered_as"] == "my-finetune"


# ── a model outside the directory the vLLM containers mount ──────────────────

def _register_outside(models_api):
    src = models_api.root / "models" / "other" / "my-llm"
    _touch(src / "config.json")
    r = models_api.client.post("/api/models/local/register",
                               json={"path": str(src), "name": "outside"})
    assert r.status_code == 200, r.text
    return src, r.json()


def _activate(models_api, model, slot="pair-a"):
    return models_api.client.post("/api/models/vllm/activate",
                                  json={"slot": slot, "model": model})


@pytest.mark.parametrize("slot", ["pair-a", "pair-b", "4gpu"])
def test_a_registered_model_outside_the_vllm_dir_is_not_loaded(models_api, symlinks, slot):
    _register_outside(models_api)
    vllm = models_api.models.VLLM_MODEL_DIR
    _touch(vllm / "qwen" / "config.json")
    assert _activate(models_api, "qwen", slot).status_code == 200

    r = _activate(models_api, "outside", slot)
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]["message"]
    assert f"the vLLM containers mount only {vllm.as_posix()}" in detail
    assert "Remove the link to it first" in detail
    assert f"then move the model folder under {vllm.as_posix()}" in detail
    assert "other/my-llm" not in detail                              # #364
    # The slot keeps what it had.
    assert os.readlink(vllm / models_api.models.VLLM_SLOTS[slot]) == "qwen"


@pytest.mark.parametrize("target", [
    os.path.join("..", "other", "my-llm"),      # relative, but out of the directory
    "hop",                                       # a link to a registered model
])
def test_a_hand_made_link_out_of_the_vllm_dir_is_not_loaded(models_api, symlinks, target):
    _register_outside(models_api)
    vllm = models_api.models.VLLM_MODEL_DIR
    (vllm / "hop").symlink_to("outside", target_is_directory=True)
    (vllm / "mine").symlink_to(target, target_is_directory=True)
    r = _activate(models_api, "mine")
    assert r.status_code == 409, r.text
    assert not (vllm / "current").is_symlink()


@pytest.mark.parametrize("target", [
    "{vllm}/qwen",                                  # absolute, into the directory
    os.path.join("..", "vllm", "qwen"),             # out of the directory and back in
    "absolute",                                     # through an absolute link
])
def test_a_link_the_container_cannot_follow_to_a_model_inside(models_api, symlinks, target):
    vllm = models_api.models.VLLM_MODEL_DIR
    _touch(vllm / "qwen" / "config.json")
    (vllm / "absolute").symlink_to(vllm / "qwen", target_is_directory=True)
    (vllm / "mine").symlink_to(target.format(vllm=vllm), target_is_directory=True)
    r = _activate(models_api, "mine")
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]["message"]
    assert "replace it with a relative link that stays inside, or with a real folder" in detail
    assert "move the model folder" not in detail
    assert not (vllm / "current").is_symlink()


def test_a_chain_through_a_registered_link_is_not_loaded(models_api, symlinks):
    src, _ = _register_outside(models_api)
    _touch(src / "child" / "config.json")
    vllm = models_api.models.VLLM_MODEL_DIR
    (vllm / "via").symlink_to(os.path.join("outside", "child"), target_is_directory=True)
    r = _activate(models_api, "via")
    assert r.status_code == 409, r.text
    assert "Remove the link to it first" in r.json()["detail"]["message"]


@pytest.mark.parametrize("target", [
    "qwen",
    os.path.join("sub", "..", "qwen"),
])
def test_a_link_that_stays_inside_through_a_subdirectory_is_loaded(models_api, symlinks, target):
    vllm = models_api.models.VLLM_MODEL_DIR
    _touch(vllm / "qwen" / "config.json")
    (vllm / "sub").mkdir()
    (vllm / "mine").symlink_to(target, target_is_directory=True)
    assert _activate(models_api, "mine").status_code == 200


def test_a_relative_link_within_the_vllm_dir_is_loaded(models_api, symlinks):
    vllm = models_api.models.VLLM_MODEL_DIR
    _touch(vllm / "qwen" / "config.json")
    (vllm / "alias").symlink_to("qwen", target_is_directory=True)
    assert _activate(models_api, "alias").status_code == 200


def test_register_and_both_lists_warn_about_a_model_outside_the_vllm_dir(models_api, symlinks):
    src, registered = _register_outside(models_api)
    vllm = models_api.models.VLLM_MODEL_DIR
    _touch(vllm / "qwen" / "config.json")
    _touch(vllm / "qwen" / "model.safetensors")
    _touch(models_api.root / "models" / "gguf" / "tiny" / "tiny.gguf")
    mounted = f"the vLLM containers mount only {vllm.as_posix()}"

    assert mounted in registered["warning"]
    listed = {m["name"]: m for m in models_api.client.get("/api/models/vllm/local").json()["models"]}
    assert mounted in listed["outside"]["warning"]
    assert listed["qwen"]["warning"] is None
    local = {m["name"]: m for m in models_api.client.get("/api/models/local").json()["models"]}
    assert mounted in local["other-my-llm"]["warning"]
    assert local["gguf-tiny"]["warning"] is None          # not registerable anyway


@pytest.mark.parametrize("rel,name,code", [
    ("checkpoints/axolotl/run1", "x", 400),     # adapter, not HF format
    ("models/whisper", "x", 400),               # not a model
    ("models/vllm/qwen", "x", 400),             # already in the vLLM dir
    ("checkpoints/nope", "x", 404),
    ("checkpoints/unsloth/merged", "../evil", 400),
    ("checkpoints/unsloth/merged", "current", 400),  # a slot link name
    ("checkpoints/unsloth/merged", "qwen", 409),     # taken
])
def test_register_rejects(models_api, rel, name, code):
    _layout(models_api.root)
    r = models_api.client.post("/api/models/local/register",
                               json={"path": str(models_api.root / rel), "name": name})
    assert r.status_code == code, r.text


def test_register_rejects_paths_outside_the_roots(models_api, tmp_path):
    _layout(models_api.root)
    outside = tmp_path / "elsewhere"
    _touch(outside / "config.json")
    r = models_api.client.post("/api/models/local/register",
                               json={"path": str(outside), "name": "x"})
    assert r.status_code == 400


# ── download ─────────────────────────────────────────────────────────────────

@pytest.fixture
def downloads(models_api, monkeypatch):
    """Fresh download state, and a Thread that records instead of fetching."""
    models = models_api.models
    monkeypatch.setattr(models, "_download_state", {})
    started = []

    class FakeThread:
        def __init__(self, target=None, **kw):
            self.target = target

        def start(self):
            started.append(self.target)

    # Only models.py's view of threading: asyncio.to_thread (the start's free
    # space check) needs the real one.
    monkeypatch.setattr(models, "threading", types.SimpleNamespace(Thread=FakeThread))
    # The start lists the repo for its free space check: never the network here.
    # One small file: a repo with none is refused (api-hf-empty-answer).
    monkeypatch.setattr(models.hf_download, "list_files", lambda repo_id, token, **_: [
        models.hf_download.RemoteFile("config.json", 2, None, None)])
    models_api.started = started
    return models_api


def _download(api, repo_id="Qwen/Qwen3-8B", local_name="qwen3-8b"):
    return api.client.post("/api/models/vllm/download",
                           json={"repo_id": repo_id, "local_name": local_name})


def test_download_starts_for_a_valid_request(downloads):
    r = _download(downloads, "Qwen/Qwen3-8B", "qwen3.8b_v2")
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "started", "repo_id": "Qwen/Qwen3-8B",
                        "local_name": "qwen3.8b_v2", "new_folder": True, "warnings": []}
    assert len(downloads.started) == 1
    status = downloads.client.get("/api/models/vllm/download/status").json()
    assert status["status"] == "running" and status["local_name"] == "qwen3.8b_v2"


def test_download_may_resume_into_an_existing_directory(downloads):
    (downloads.models.VLLM_MODEL_DIR / "half").mkdir(parents=True)
    assert _download(downloads, local_name="half").status_code == 200


@pytest.mark.parametrize("local_name", [
    "", "   ", "a/b", "..", "../evil", "a..b", ".hidden", "a\\b",
    "current", "current-b", "large",          # slot link names
])
def test_download_rejects_bad_local_names(downloads, local_name):
    r = _download(downloads, local_name=local_name)
    assert r.status_code == 400, r.text
    assert downloads.started == []
    assert downloads.client.get("/api/models/vllm/download/status").json() == {}


def test_download_rejects_a_name_that_is_already_a_symlink(downloads, symlinks, tmp_path):
    """snapshot_download writes through a symlink: it would overwrite the target."""
    registered = tmp_path / "somewhere-else"
    registered.mkdir()
    vllm = downloads.models.VLLM_MODEL_DIR
    vllm.mkdir(parents=True)
    (vllm / "my-finetune").symlink_to(registered, target_is_directory=True)
    r = _download(downloads, local_name="my-finetune")
    assert r.status_code == 409, r.text
    assert downloads.started == []
    assert list(registered.iterdir()) == []


@pytest.mark.parametrize("repo_id", [
    "", "gpt2", "/Qwen/Qwen3-8B", "Qwen/", "/Qwen", "../etc/passwd",
    "Qwen/../x", "Qwen/Qwen3..8B", "a/b/c", "Qwen/Qwen 3", "Qwen/Qwen3-8B?x=1",
    "Qwen\\Qwen3-8B", ".Qwen/x",
])
def test_download_rejects_bad_repo_ids(downloads, repo_id):
    r = _download(downloads, repo_id=repo_id)
    assert r.status_code == 400, r.text
    assert downloads.started == []


def test_repo_id_with_a_trailing_newline_is_invalid():
    # The routes strip() their input first, so this is only visible on the check itself.
    from api import models as models_mod
    assert models_mod._valid_repo_id("Qwen/Qwen3-8B")
    assert not models_mod._valid_repo_id("Qwen/Qwen3-8B\n")


@pytest.mark.parametrize("repo_id", ["Qwen/Qwen3-8B", "meta-llama/Llama-3.1-8B",
                                     "org_x/model.v2", "a/b"])
def test_download_accepts_owner_name_repo_ids(downloads, repo_id):
    assert _download(downloads, repo_id=repo_id).status_code == 200


def test_download_refuses_a_second_concurrent_download(downloads):
    assert _download(downloads).status_code == 200
    assert _download(downloads, local_name="other").status_code == 409


# ── blocking work stays off the event loop ───────────────────────────────────

def test_disk_scans_do_not_run_on_the_event_loop(models_api, monkeypatch):
    """Sizing models walks the whole tree; on the loop it would stall every
    other request (and /ws) for as long as the scan takes."""
    _layout(models_api.root)
    real = models_api.models._dir_size_gb
    on_loop = []

    def spy(d):
        try:
            asyncio.get_running_loop()
            on_loop.append(d)
        except RuntimeError:
            pass
        return real(d)

    monkeypatch.setattr(models_api.models, "_dir_size_gb", spy)
    assert models_api.client.get("/api/models/local").status_code == 200
    assert models_api.client.get("/api/models/vllm/local").status_code == 200
    assert on_loop == []
    # ...and the spy really saw both scans: qwen (vllm/local) plus discovery.
    monkeypatch.setattr(models_api.models, "_dir_size_gb", lambda d: on_loop.append(d) or 0.0)
    models_api.client.get("/api/models/vllm/local")
    assert on_loop, "spy was not exercised"


# ── /models/vllm/models: default endpoint follows the active profile ─────────

def _vllm_backend(monkeypatch, models_api, replies):
    """replies: {host: model ids | Exception}. Returns the list of hosts requested."""
    seen = []

    def handler(request):
        seen.append(request.url.host)
        r = replies[request.url.host]
        if isinstance(r, Exception):
            raise r
        return httpx.Response(200, json={"object": "list", "data": [{"id": i} for i in r]})

    real = httpx.AsyncClient
    monkeypatch.setattr(models_api.models.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return seen


def test_vllm_models_defaults_to_the_active_profiles_endpoints(models_api, monkeypatch):
    from main import state
    monkeypatch.setitem(state, "running_services", ["open-webui", "vllm-pair-b", "vllm-huihui"])
    seen = _vllm_backend(monkeypatch, models_api,
                         {"vllm-pair-b": ["qwen"], "vllm-huihui": ["huihui"]})

    r = models_api.client.get("/api/models/vllm/models")
    assert r.status_code == 200, r.text
    body = r.json()
    assert seen == ["vllm-pair-b", "vllm-huihui"]  # never the old vllm-pair-a default
    assert [(m["id"], m["endpoint"]) for m in body["data"]] == [
        ("qwen", "vllm-pair-b"), ("huihui", "vllm-huihui")]
    assert body["errors"] == {}


def test_vllm_models_partial_failure_still_returns_the_reachable_endpoint(models_api, monkeypatch):
    from main import state
    monkeypatch.setitem(state, "running_services", ["vllm-pair-a", "vllm-pair-b"])
    _vllm_backend(monkeypatch, models_api,
                  {"vllm-pair-a": httpx.ConnectError("Temporary failure in name resolution"),
                   "vllm-pair-b": ["qwen"]})
    r = models_api.client.get("/api/models/vllm/models")
    assert r.status_code == 200
    assert [m["id"] for m in r.json()["data"]] == ["qwen"]
    assert "vllm-pair-a" in r.json()["errors"]


def test_vllm_models_503_when_no_vllm_service_is_running(models_api, monkeypatch):
    from main import state
    monkeypatch.setitem(state, "running_services", ["open-webui"])
    seen = _vllm_backend(monkeypatch, models_api, {})
    r = models_api.client.get("/api/models/vllm/models")
    assert r.status_code == 503
    assert "No vLLM service is running" in r.json()["detail"]["message"]
    assert seen == []


def test_vllm_models_503_with_reason_when_nothing_is_reachable(models_api, monkeypatch):
    from main import state
    monkeypatch.setitem(state, "running_services", ["vllm-pair-a"])
    _vllm_backend(monkeypatch, models_api,
                  {"vllm-pair-a": httpx.ConnectError("Temporary failure in name resolution")})
    r = models_api.client.get("/api/models/vllm/models")
    assert r.status_code == 503
    assert "vllm-pair-a" in r.json()["detail"]["message"]
    # the exception text names the host; only its type reaches the client
    assert "ConnectError" in r.json()["detail"]["message"]
    assert "Temporary failure in name resolution" not in r.json()["detail"]["message"]


def test_vllm_models_explicit_endpoint_still_works_and_unknown_is_400(models_api, monkeypatch):
    seen = _vllm_backend(monkeypatch, models_api, {"vllm-4gpu": ["big"]})
    r = models_api.client.get("/api/models/vllm/models", params={"endpoint": "vllm-4gpu"})
    assert r.status_code == 200
    assert seen == ["vllm-4gpu"]
    assert models_api.client.get("/api/models/vllm/models",
                                 params={"endpoint": "nope"}).status_code == 400


# ── names, answers and settings the above do not try ─────────────────────────

def _found(api):
    r = api.client.get("/api/models/local")
    assert r.status_code == 200, r.text
    return {m["name"]: m for m in r.json()["models"]}


def test_the_scan_looks_so_deep_and_skips_caches_and_hidden_folders(models_api, symlinks):
    m, c = models_api.root / "models", models_api.root / "checkpoints"
    _touch(m / "config.json")                   # a stray file does not make the root a model
    _touch(m / "a" / "b" / "c" / "four" / "config.json")
    _touch(m / "a" / "b" / "c" / "d" / "five" / "config.json")
    _touch(m / "ollama" / "blob" / "x.gguf")
    _touch(m / ".cache" / "snapshot" / "config.json")
    _touch(c / "ollama" / "config.json")        # the caches are those under models/ only
    (m / "again").symlink_to(c / "ollama", target_is_directory=True)

    assert sorted(_found(models_api)) == ["a-b-c-four", "ollama"]


def _vllm_local(api):
    r = api.client.get("/api/models/vllm/local")
    assert r.status_code == 200, r.text
    return r.json()


def test_a_host_without_a_model_directory_lists_nothing(models_api):
    body = _vllm_local(models_api)
    assert body["models"] == [] and set(body["slots"].values()) == {None}


def test_the_vllm_list_holds_model_folders_only(models_api, symlinks):
    vllm = models_api.models.VLLM_MODEL_DIR
    _touch(vllm / "qwen" / "config.json")
    _touch(vllm / "qwen" / "model.safetensors")
    _touch(vllm / ".hidden" / "config.json")
    _touch(vllm / ".hidden" / "model.safetensors")
    _touch(vllm / "notes.txt")
    (vllm / "current").symlink_to("qwen", target_is_directory=True)
    (vllm / "large").symlink_to("removed", target_is_directory=True)

    body = _vllm_local(models_api)

    assert [(m["name"], m["registered_from"]) for m in body["models"]] == [("qwen", None)]
    assert body["slots"] == {"pair-a": "qwen", "pair-b": None, "4gpu": None}


@pytest.mark.parametrize("make", [
    lambda marker: marker.write_bytes(b"\xff\xfe"),
    lambda marker: marker.mkdir(),
], ids=["not text", "not readable"])
def test_a_marker_that_cannot_be_read_does_not_break_the_list(models_api, make):
    half = models_api.models.VLLM_MODEL_DIR / "half"
    half.mkdir(parents=True)
    make(half / models_api.models.DOWNLOADING_MARKER)

    [download] = _vllm_local(models_api)["incomplete_downloads"]

    assert (download["name"], download["repo_id"]) == ("half", None)


@pytest.mark.parametrize("slot, model, status", [
    ("no-such-slot", "qwen", 400),
    ("pair-a", "not-there", 404),
    ("pair-a", "current", 404),             # a slot link is not a model to load
], ids=["unknown slot", "unknown model", "a slot name"])
def test_a_refused_activation_leaves_the_slot_as_it_was(models_api, symlinks, slot, model, status):
    vllm = models_api.models.VLLM_MODEL_DIR
    _touch(vllm / "qwen" / "config.json")
    assert _activate(models_api, "qwen").status_code == 200

    assert _activate(models_api, model, slot).status_code == status

    assert os.readlink(vllm / "current") == "qwen"


def test_activation_gets_past_what_an_interrupted_one_left(models_api, symlinks):
    vllm = models_api.models.VLLM_MODEL_DIR
    _touch(vllm / "qwen" / "config.json")
    (vllm / ".current.tmp").symlink_to("removed-long-ago")

    r = _activate(models_api, "qwen")

    assert r.status_code == 200, r.text
    assert os.readlink(vllm / "current") == "qwen"


def test_an_endpoint_that_answers_with_an_error_is_not_an_empty_one(models_api, monkeypatch):
    real = httpx.AsyncClient
    monkeypatch.setattr(models_api.models.httpx, "AsyncClient", lambda **kw: real(
        transport=httpx.MockTransport(lambda req: httpx.Response(500, json={"data": []})), **kw))

    r = models_api.client.get("/api/models/vllm/models", params={"endpoint": "vllm-4gpu"})

    assert r.status_code == 503, r.text
