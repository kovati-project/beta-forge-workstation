"""
#398: a download never silently replaces a model, and partial downloads can
be listed with their repo id, resumed and deleted.

Nothing here reaches the network: the download thread is captured, not run,
unless a test runs it with a fake fetch_file.
"""

import types
from pathlib import Path

import pytest


@pytest.fixture
def dl(api, monkeypatch, tmp_path):
    from api import activity, hf_download, models
    vllm = tmp_path / "data" / "models" / "vllm"
    vllm.mkdir(parents=True)
    monkeypatch.setattr(models, "VLLM_MODEL_DIR", vllm)
    monkeypatch.setattr(models, "MODELS_ROOT", tmp_path / "data" / "models")
    monkeypatch.setattr(models, "ENV_FILE", api.env_file)
    monkeypatch.setattr(models, "_download_state", {})
    for k in ("HF_TOKEN", "HUGGINGFACE_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    started = []

    class FakeThread:
        def __init__(self, target=None, **kw):
            self.target = target

        def start(self):
            started.append(self.target)

    # Only models.py's view of threading: asyncio.to_thread needs the real one.
    monkeypatch.setattr(models, "threading", types.SimpleNamespace(Thread=FakeThread))
    monkeypatch.setattr(hf_download, "list_files",
                        lambda repo_id, token: [hf_download.RemoteFile("config.json", 2)])
    activity.activity_log.clear()
    return types.SimpleNamespace(client=api.client, models=models, vllm=vllm, started=started,
                                 hf=hf_download, activity=activity, monkeypatch=monkeypatch,
                                 outside=tmp_path / "outside")


def _post(dl, local_name="qwen3", repo_id="Qwen/Qwen3-8B", **extra):
    return dl.client.post("/api/models/vllm/download",
                          json={"repo_id": repo_id, "local_name": local_name, **extra})


def _model(dl, name="qwen3", partial_repo=None):
    d = dl.vllm / name
    d.mkdir()
    (d / "config.json").write_text("{}")
    if partial_repo is not None:
        (d / dl.models.DOWNLOADING_MARKER).write_text(partial_repo)
    return d


def _serve(dl, slot_link, name):
    (dl.vllm / slot_link).symlink_to(name)


# ── 409 unless overwrite ─────────────────────────────────────────────────────

def test_download_into_an_existing_model_is_refused(dl):
    _model(dl)
    r = _post(dl)
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "model_exists" and detail["slots"] == []
    assert "qwen3 already exists" in detail["message"] and "overwrite" in detail["message"]
    assert dl.started == []
    assert dl.models._download_state == {}


def test_refusal_names_the_slot_serving_the_model(dl, symlinks):
    _model(dl)
    _serve(dl, "current", "qwen3")
    _serve(dl, "large", "qwen3")
    r = _post(dl)
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["slots"] == ["pair-a", "4gpu"]
    assert "served by pair-a, 4gpu" in detail["message"]


def test_overwrite_true_downloads_into_the_existing_model(dl):
    _model(dl)
    r = _post(dl, overwrite=True)
    assert r.status_code == 200, r.text
    assert len(dl.started) == 1


def test_a_partial_download_resumes_without_overwrite(dl):
    _model(dl, partial_repo="Qwen/Qwen3-8B\n")
    assert _post(dl).status_code == 200
    assert len(dl.started) == 1


def test_a_new_name_needs_no_overwrite(dl):
    assert _post(dl, local_name="fresh").status_code == 200


def test_overwrite_defaults_to_false(dl):
    _model(dl)
    assert _post(dl, overwrite=False).status_code == 409


# ── the marker carries the repo id ───────────────────────────────────────────

def test_marker_holds_the_repo_id_and_the_listing_returns_it(dl):
    def cut_off(http, repo_id, rf, dest, cancel, on_progress):
        assert (Path(dest) / dl.models.DOWNLOADING_MARKER).read_text().strip() == "Qwen/Qwen3-8B"
        raise OSError("connection reset")

    dl.monkeypatch.setattr(dl.hf, "fetch_file", cut_off)
    assert _post(dl).status_code == 200
    dl.started[-1]()
    assert dl.models._download_state["status"] == "error"

    local = dl.client.get("/api/models/vllm/local").json()
    assert local["incomplete"] == ["qwen3"]
    assert local["incomplete_downloads"] == [
        {"name": "qwen3", "repo_id": "Qwen/Qwen3-8B", "size_gb": 0.0}]


def test_resume_rewrites_the_marker_with_the_repo_id(dl):
    # A marker without a repo id (empty) gets one when the download resumes.
    d = _model(dl, partial_repo="")
    local = dl.client.get("/api/models/vllm/local").json()
    assert local["incomplete_downloads"][0]["repo_id"] is None

    seen = []
    dl.monkeypatch.setattr(dl.hf, "fetch_file", lambda *a, **kw: seen.append(
        (d / dl.models.DOWNLOADING_MARKER).read_text().strip()) or (_ for _ in ()).throw(OSError()))
    assert _post(dl).status_code == 200
    dl.started[-1]()
    assert seen == ["Qwen/Qwen3-8B"]
    local = dl.client.get("/api/models/vllm/local").json()
    assert local["incomplete_downloads"][0]["repo_id"] == "Qwen/Qwen3-8B"


def test_a_garbage_marker_gives_no_repo_id(dl):
    _model(dl, partial_repo="../../etc/passwd\n")
    local = dl.client.get("/api/models/vllm/local").json()
    assert local["incomplete_downloads"][0]["repo_id"] is None


# ── DELETE /api/models/vllm/download/incomplete/{name} ───────────────────────

def _delete(dl, name):
    return dl.client.delete(f"/api/models/vllm/download/incomplete/{name}")


def test_delete_removes_a_partial_download(dl):
    d = _model(dl, partial_repo="Qwen/Qwen3-8B\n")
    r = _delete(dl, "qwen3")
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "deleted", "name": "qwen3"}
    assert not d.exists()
    assert "deleted incomplete download qwen3" in dl.activity.activity_log[0]["detail"]
    assert dl.client.get("/api/models/vllm/local").json()["incomplete"] == []


def test_delete_refuses_a_complete_model(dl):
    d = _model(dl)
    r = _delete(dl, "qwen3")
    assert r.status_code == 409
    assert d.exists()


def test_delete_refuses_a_model_a_slot_serves(dl, symlinks):
    d = _model(dl, partial_repo="Qwen/Qwen3-8B\n")
    _serve(dl, "current-b", "qwen3")
    r = _delete(dl, "qwen3")
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["slots"] == ["pair-b"]
    assert d.exists()


def test_delete_refuses_the_download_in_progress(dl):
    d = _model(dl, partial_repo="Qwen/Qwen3-8B\n")
    assert _post(dl).status_code == 200      # running, thread not run
    r = _delete(dl, "qwen3")
    assert r.status_code == 409
    assert d.exists()


def test_delete_refuses_paths_outside_the_model_dir(dl, symlinks):
    dl.outside.mkdir()
    (dl.outside / dl.models.DOWNLOADING_MARKER).write_text("a/b")
    (dl.vllm / "escape").symlink_to(dl.outside, target_is_directory=True)
    assert _delete(dl, "escape").status_code == 400
    assert dl.outside.exists()
    for bad in ("..", ".hidden", "current", "large", "a..b"):
        assert _delete(dl, bad).status_code in (400, 404, 405), bad
    assert dl.vllm.exists()


def test_delete_of_a_missing_name_is_404(dl):
    assert _delete(dl, "nope").status_code == 404


def test_delete_is_admin_only(dl):
    from api import access
    assert access.requires_admin("DELETE", "/api/models/vllm/download/incomplete/qwen3")
    assert not access.requires_admin("GET", "/api/models/vllm/local")
