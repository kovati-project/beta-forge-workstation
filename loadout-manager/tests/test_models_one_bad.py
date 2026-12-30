"""
api-models-one-bad, api-hf-empty-answer: one bad entry does not take a model
list down, a folder that cannot be read says so, and a Hub answer without
files does not end as a finished download.

* A link loop, a broken link or an unreadable folder in models/vllm is left out
  of the lists and named under ``skipped``; the rest is listed (200).
* models/vllm that cannot be read: every route that reads it answers 503 with
  a fixed message and no path.
* models/extra that cannot be read: named under ``skipped`` in the local list,
  and register says it cannot be read instead of 404.
* The Hub answers ``{}`` or lists no files: the download fails with a message
  and leaves no empty folder.

"Cannot be read" is made two ways: Path.iterdir raising PermissionError
(everywhere), and a real chmod 000 (POSIX, not as root, which reads anyway).
"""

import os
import sys
import types
from pathlib import Path

import pytest

real_posix_permissions = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0,
    reason="needs POSIX permissions that apply (not Windows, not root)")


@pytest.fixture
def m(api, monkeypatch, tmp_path):
    from api import models
    root = tmp_path / "data"
    vllm = root / "models" / "vllm"
    vllm.mkdir(parents=True)
    monkeypatch.setattr(models, "MODELS_ROOT", root / "models")
    monkeypatch.setattr(models, "CHECKPOINTS_ROOT", root / "checkpoints")
    monkeypatch.setattr(models, "VLLM_MODEL_DIR", vllm)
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
    real_list_files = models.hf_download.list_files
    monkeypatch.setattr(models.hf_download, "list_files", lambda repo_id, token: [
        models.hf_download.RemoteFile("config.json", 2, None, None)])
    return types.SimpleNamespace(client=api.client, models=models, root=root,
                                 models_root=root / "models", vllm=vllm, started=started,
                                 tmp=tmp_path, real_list_files=real_list_files)


def _model(d: Path) -> Path:
    d.mkdir(parents=True)
    (d / "config.json").write_text("{}")
    (d / "model.safetensors").write_text("weights")
    return d


def _cannot_list(monkeypatch, *directories):
    real = Path.iterdir

    def iterdir(self):
        if self in directories:
            raise PermissionError(13, "denied")
        return real(self)
    monkeypatch.setattr(Path, "iterdir", iterdir)


@pytest.fixture
def locked():
    """chmod 000 for the test, then back, so that tmp_path can be removed."""
    done = []

    def lock(d: Path):
        d.chmod(0)
        done.append(d)
    yield lock
    for d in done:
        d.chmod(0o755)


# ── one bad entry in models/vllm ─────────────────────────────────────────────

def _bad_entries(m, symlinks_ok):
    _model(m.vllm / "qwen")
    _model(m.vllm / "locked")
    if symlinks_ok:
        (m.vllm / "loop").symlink_to("loop", target_is_directory=True)
        (m.vllm / "broken").symlink_to("gone", target_is_directory=True)


def test_a_link_loop_and_a_broken_link_are_skipped_and_named(m, symlinks, monkeypatch):
    _bad_entries(m, True)
    _cannot_list(monkeypatch, m.vllm / "locked")
    r = m.client.get("/api/models/vllm/local")
    assert r.status_code == 200, r.text
    body = r.json()
    assert [x["name"] for x in body["models"]] == ["qwen"]
    assert body["skipped"] == [
        {"name": "broken", "reason": m.models.SKIP_BROKEN},
        {"name": "locked", "reason": m.models.SKIP_UNREADABLE},
        {"name": "loop", "reason": m.models.SKIP_LOOP},
    ]
    assert str(m.tmp) not in r.text


def test_an_unreadable_entry_is_skipped_and_the_rest_listed(m, monkeypatch):
    _bad_entries(m, False)
    _cannot_list(monkeypatch, m.vllm / "locked")
    r = m.client.get("/api/models/vllm/local")
    assert r.status_code == 200, r.text
    assert [x["name"] for x in r.json()["models"]] == ["qwen"]
    assert r.json()["skipped"] == [{"name": "locked", "reason": m.models.SKIP_UNREADABLE}]


@real_posix_permissions
def test_a_really_unreadable_entry_is_skipped(m, locked):
    _bad_entries(m, False)
    locked(m.vllm / "locked")
    r = m.client.get("/api/models/vllm/local")
    assert r.status_code == 200, r.text
    assert [x["name"] for x in r.json()["models"]] == ["qwen"]
    assert r.json()["skipped"] == [{"name": "locked", "reason": m.models.SKIP_UNREADABLE}]


def test_a_link_loop_in_models_vllm_does_not_break_the_local_list(m, symlinks):
    """It was a bare 500: Path.resolve() raised RuntimeError."""
    _bad_entries(m, True)
    _model(m.models_root / "run1")
    r = m.client.get("/api/models/local")
    assert r.status_code == 200, r.text
    assert [x["name"] for x in r.json()["models"]] == ["run1"]
    assert r.json()["skipped"] == []


# ── models/vllm cannot be read ───────────────────────────────────────────────

def _routes(m):
    _model(m.models_root / "run1")
    return [
        ("GET", "/api/models/local", None),
        ("GET", "/api/models/vllm/local", None),
        ("POST", "/api/models/vllm/download", {"repo_id": "Qwen/Qwen3-8B", "local_name": "q"}),
        ("POST", "/api/models/vllm/activate", {"slot": "pair-a", "model": "qwen"}),
        ("POST", "/api/models/local/register",
         {"path": str(m.models_root / "run1"), "name": "run1"}),
        ("DELETE", "/api/models/vllm/incomplete/qwen", None),
    ]


def _assert_unreadable_answers(m):
    for method, url, body in _routes(m):
        r = m.client.request(method, url, json=body)
        assert r.status_code == 503, (url, r.text)
        assert r.json() == {"detail": {"message": m.models.VLLM_DIR_UNREADABLE}}, url
        assert str(m.tmp) not in r.text and "PermissionError" not in r.text
    assert m.started == []


def test_unreadable_models_vllm_is_a_clear_503_on_every_route(m, monkeypatch):
    _cannot_list(monkeypatch, m.vllm)
    _assert_unreadable_answers(m)


@real_posix_permissions
def test_really_unreadable_models_vllm_is_a_clear_503_on_every_route(m, locked):
    locked(m.vllm)
    _assert_unreadable_answers(m)


# ── models/extra cannot be read ──────────────────────────────────────────────

def test_unreadable_models_extra_is_named_and_the_rest_listed(m, monkeypatch):
    _model(m.models_root / "run1")
    _model(m.models_root / "extra" / "mine")
    _cannot_list(monkeypatch, m.models_root / "extra")
    r = m.client.get("/api/models/local")
    assert r.status_code == 200, r.text
    assert [x["name"] for x in r.json()["models"]] == ["run1"]
    assert r.json()["skipped"] == [{"name": "models/extra",
                                    "reason": m.models.SKIP_UNREADABLE}]
    assert str(m.tmp) not in str(r.json()["skipped"])


def test_register_of_a_folder_that_cannot_be_listed_says_so(m, monkeypatch):
    d = _model(m.models_root / "extra" / "mine")
    _cannot_list(monkeypatch, d)
    r = m.client.post("/api/models/local/register", json={"path": str(d), "name": "mine"})
    assert r.status_code == 503, r.text
    assert r.json() == {"detail": {"message": m.models.MODEL_FOLDER_UNREADABLE}}


@real_posix_permissions
def test_really_unreadable_models_extra(m, locked):
    _model(m.models_root / "run1")
    d = _model(m.models_root / "extra" / "mine")
    locked(m.models_root / "extra")
    r = m.client.get("/api/models/local")
    assert r.status_code == 200, r.text
    assert [x["name"] for x in r.json()["models"]] == ["run1"]
    assert r.json()["skipped"] == [{"name": "models/extra",
                                    "reason": m.models.SKIP_UNREADABLE}]
    # It said 404 "Not found".
    r = m.client.post("/api/models/local/register", json={"path": str(d), "name": "mine"})
    assert r.status_code == 503, r.text
    assert r.json() == {"detail": {"message": m.models.MODEL_FOLDER_UNREADABLE}}


def test_register_of_a_missing_path_is_still_404(m):
    r = m.client.post("/api/models/local/register",
                      json={"path": str(m.models_root / "nothing"), "name": "x"})
    assert r.status_code == 404, r.text


# ── the Hub lists no files ───────────────────────────────────────────────────

def _fake_hub(monkeypatch, answer):
    """huggingface_hub whose list_repo_tree iterates ``answer`` as the real one
    iterates the JSON it gets: ``{}`` gives nothing."""
    hub = types.ModuleType("huggingface_hub")

    class HfApi:
        def __init__(self, token=None):
            pass

        def list_repo_tree(self, repo_id, recursive, revision):
            return iter(answer)
    hub.HfApi = HfApi
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)


def _status(m):
    return m.client.get("/api/models/vllm/download/status").json()


@pytest.mark.parametrize("answer", [{}, []], ids=["empty-object", "no-files"])
def test_a_hub_answer_without_files_is_refused_at_the_start(m, monkeypatch, answer):
    monkeypatch.setattr(m.models.hf_download, "list_files", m.real_list_files)
    _fake_hub(monkeypatch, answer)
    r = m.client.post("/api/models/vllm/download",
                      json={"repo_id": "Qwen/Qwen3-8B", "local_name": "qwen3"})
    assert r.status_code == 400, r.text
    assert r.json()["detail"]["message"] == str(m.models.NoFiles("Qwen/Qwen3-8B"))
    assert m.started == []
    assert not (m.vllm / "qwen3").exists()


def _listed_late(m, monkeypatch, answer):
    """The start's listing times out; the worker then gets ``answer``."""
    calls = []

    def list_files(repo_id, token):
        calls.append(repo_id)
        if len(calls) == 1:
            raise TimeoutError()
        return answer
    monkeypatch.setattr(m.models.hf_download, "list_files", list_files)


def test_a_late_listing_without_files_fails_and_leaves_no_folder(m, monkeypatch):
    _listed_late(m, monkeypatch, [])
    r = m.client.post("/api/models/vllm/download",
                      json={"repo_id": "Qwen/Qwen3-8B", "local_name": "qwen3"})
    assert r.status_code == 200, r.text
    m.started[-1]()
    s = _status(m)
    assert s["status"] == "error", s
    assert s["error"] == str(m.models.NoFiles("Qwen/Qwen3-8B"))
    assert s["percent"] != 100.0
    assert not (m.vllm / "qwen3").exists()


def test_a_late_listing_without_files_leaves_a_finished_model_as_it_was(m, monkeypatch):
    d = _model(m.vllm / "qwen3")
    _listed_late(m, monkeypatch, [])
    r = m.client.post("/api/models/vllm/download",
                      json={"repo_id": "Qwen/Qwen3-8B", "local_name": "qwen3",
                            "overwrite": True})
    assert r.status_code == 200, r.text
    m.started[-1]()
    assert _status(m)["status"] == "error"
    assert sorted(p.name for p in d.iterdir()) == ["config.json", "model.safetensors"]


def test_a_failed_download_keeps_a_folder_it_made_that_is_not_empty(m, monkeypatch):
    """The clean-up removes only what holds nothing but the download's own files."""
    def list_files(repo_id, token):
        if m.started:            # the worker: something else wrote into the folder
            (m.vllm / "qwen3" / "copied-in.txt").write_text("not ours")
            return []
        raise TimeoutError()
    monkeypatch.setattr(m.models.hf_download, "list_files", list_files)
    assert m.client.post("/api/models/vllm/download",
                         json={"repo_id": "Qwen/Qwen3-8B",
                               "local_name": "qwen3"}).status_code == 200
    m.started[-1]()
    s = _status(m)
    assert s["status"] == "error"
    assert (m.vllm / "qwen3" / "copied-in.txt").exists()
    # It says so: Delete under Incomplete downloads would remove that file too.
    assert s["error"] == (str(m.models.NoFiles("Qwen/Qwen3-8B")) + ". "
                          + m.models.LEFT_OTHER_FILES.format(name="qwen3"))
    assert m.client.get("/api/models/vllm/local").json()["incomplete"] == ["qwen3"]


# ── a failed download keeps what was there before (review of #997) ───────────

def _fails_late(m, monkeypatch, how):
    """The start's listing times out; in the worker the download then fails:
    ``empty`` lists no files, ``error`` cannot list the repo."""
    def list_files(repo_id, token):
        if m.started and how == "empty":
            return []
        if m.started:
            raise OSError("the Hub could not be reached")
        raise TimeoutError()
    monkeypatch.setattr(m.models.hf_download, "list_files", list_files)


@pytest.mark.parametrize("how", ["empty", "error"])
@pytest.mark.parametrize("before", [{}, {"notes.txt": "mine"},
                                    {".downloading": "Qwen/Qwen3-8B\n"}],
                         ids=["empty-folder", "user-file", "marker-only"])
def test_a_failed_download_keeps_a_folder_that_was_there_before(m, monkeypatch, how, before):
    d = m.vllm / "qwen3"
    d.mkdir()
    for name, text in before.items():
        (d / name).write_text(text)
    _fails_late(m, monkeypatch, how)
    r = m.client.post("/api/models/vllm/download",
                      json={"repo_id": "Qwen/Qwen3-8B", "local_name": "qwen3", "overwrite": True})
    assert r.status_code == 200, r.text
    assert r.json()["new_folder"] is False
    m.started[-1]()
    s = _status(m)
    assert s["status"] == "error"
    assert d.is_dir()
    assert {p.name: p.read_text() for p in d.iterdir()} == before
    # Said for the one listed under Incomplete downloads, whose Delete removes it all.
    left = m.models.LEFT_WAS_THERE.format(name="qwen3")
    assert s["error"].endswith(left) is (".downloading" in before), s["error"]


def test_a_download_that_fails_after_the_listing_keeps_its_folder_as_incomplete(m, monkeypatch):
    """Once the repo is listed the folder is a partial download, kept so that
    the same download carries on from it: only a failure before that removes it."""
    def fetch_file(*args, **kwargs):
        raise m.models.hf_download.DownloadError("the file could not be fetched")
    monkeypatch.setattr(m.models.hf_download, "fetch_file", fetch_file)
    r = m.client.post("/api/models/vllm/download",
                      json={"repo_id": "Qwen/Qwen3-8B", "local_name": "qwen3"})
    assert r.status_code == 200, r.text
    m.started[-1]()
    assert _status(m)["status"] == "error"
    assert (m.vllm / "qwen3" / m.models.DOWNLOADING_MARKER).exists()
    local = m.client.get("/api/models/vllm/local").json()
    assert local["incomplete"] == ["qwen3"]


def test_a_folder_that_could_not_be_made_is_not_logged_as_left_behind(m, monkeypatch, caplog):
    real = Path.mkdir

    def mkdir(self, *args, **kwargs):
        if self == m.vllm / "qwen3":
            raise PermissionError(13, "denied")
        return real(self, *args, **kwargs)
    monkeypatch.setattr(Path, "mkdir", mkdir)
    assert m.client.post("/api/models/vllm/download",
                         json={"repo_id": "Qwen/Qwen3-8B",
                               "local_name": "qwen3"}).status_code == 200
    with caplog.at_level("WARNING", logger="api.models"):
        m.started[-1]()
    assert _status(m)["status"] == "error"
    assert not (m.vllm / "qwen3").exists()
    assert "could not be removed" not in caplog.text


def test_register_of_a_path_that_is_too_long_is_404(m, monkeypatch):
    import errno

    def resolve(self, strict=False):
        raise OSError(errno.ENAMETOOLONG, "File name too long")
    monkeypatch.setattr(Path, "resolve", resolve)
    r = m.client.post("/api/models/local/register",
                      json={"path": str(m.models_root / "x"), "name": "x"})
    assert r.status_code == 404, r.text


# ── review of #997, items 2, 3, 4 and 7 (models-follow-ups) ──────────────────

def _assert_unreadable_refused(m, r, slot_before):
    assert r.status_code == 409, r.text
    assert set(r.json()["detail"]) == {"message"}
    assert m.models.SKIP_UNREADABLE in r.json()["detail"]["message"]
    assert str(m.tmp) not in r.text and "PermissionError" not in r.text
    assert m.started == []
    slot = m.vllm / "current"
    assert (os.readlink(slot) if slot.is_symlink() else None) == slot_before


def _download_and_activate_refused(m, symlinks_ok):
    """The entry ``locked`` is listed under ``skipped``: a download into it is
    refused (it was a bare 500) and so is loading it (it answered 200 and
    pointed the slot at it)."""
    _model(m.vllm / "qwen")
    slot_before = None
    if symlinks_ok:
        (m.vllm / "current").symlink_to("qwen", target_is_directory=True)
        slot_before = "qwen"
    local = m.client.get("/api/models/vllm/local").json()
    assert {"name": "locked", "reason": m.models.SKIP_UNREADABLE} in local["skipped"]
    for overwrite in (False, True):
        r = m.client.post("/api/models/vllm/download", json={
            "repo_id": "Qwen/Qwen3-8B", "local_name": "locked", "overwrite": overwrite})
        _assert_unreadable_refused(m, r, slot_before)
    r = m.client.post("/api/models/vllm/activate", json={"slot": "pair-a", "model": "locked"})
    _assert_unreadable_refused(m, r, slot_before)
    assert "slot is left as it is" in r.text


def test_an_unreadable_entry_cannot_be_downloaded_into_or_loaded(m, monkeypatch, request):
    symlinks_ok = os.name != "nt"
    if symlinks_ok:
        request.getfixturevalue("symlinks")
    _model(m.vllm / "locked")
    _cannot_list(monkeypatch, m.vllm / "locked")
    _download_and_activate_refused(m, symlinks_ok)


@real_posix_permissions
def test_a_really_unreadable_entry_cannot_be_downloaded_into_or_loaded(m, locked):
    _model(m.vllm / "locked")
    locked(m.vllm / "locked")
    _download_and_activate_refused(m, True)


@real_posix_permissions
def test_an_entry_that_cannot_be_searched_cannot_be_downloaded_into_or_loaded(m):
    """Readable but without search (x) permission: listed, but nothing in it can
    be opened."""
    d = _model(m.vllm / "locked")
    d.chmod(0o644)
    try:
        _download_and_activate_refused(m, True)
    finally:
        d.chmod(0o755)


def test_a_folder_that_was_removed_before_the_start_is_not_unreadable(m):
    """_entry_problem says nothing for a name that is not there: a new download."""
    r = m.client.post("/api/models/vllm/download",
                      json={"repo_id": "Qwen/Qwen3-8B", "local_name": "fresh"})
    assert r.status_code == 200, r.text


def _deep(m):
    deep = m.models_root / "a" / "b" / "c" / "d"      # depth 4, the scan's limit
    _model(deep / "model")
    return deep


def test_an_unreadable_folder_at_the_depth_limit_is_named(m, monkeypatch):
    """It was left out without a word: the scan does not list below that depth."""
    _model(m.models_root / "run1")
    deep = _deep(m)
    _cannot_list(monkeypatch, deep)
    r = m.client.get("/api/models/local")
    assert r.status_code == 200, r.text
    assert [x["name"] for x in r.json()["models"]] == ["run1"]
    assert r.json()["skipped"] == [{"name": "models/a/b/c/d",
                                    "reason": m.models.SKIP_UNREADABLE}]


def test_a_readable_folder_at_the_depth_limit_is_not_named(m):
    _deep(m)
    r = m.client.get("/api/models/local")
    assert r.json()["models"] == [] and r.json()["skipped"] == []


@real_posix_permissions
def test_a_really_unreadable_folder_at_the_depth_limit_is_named(m, locked):
    deep = _deep(m)
    locked(deep)
    r = m.client.get("/api/models/local")
    assert r.status_code == 200, r.text
    assert r.json()["skipped"] == [{"name": "models/a/b/c/d",
                                    "reason": m.models.SKIP_UNREADABLE}]


@pytest.mark.parametrize("what", ["file", "empty file", "empty subfolder"])
def test_what_is_copied_in_while_a_failed_download_is_cleaned_up_is_kept(m, monkeypatch, what):
    """Between _holds_nothing and the removal: only the download's own files
    go, then rmdir, which fails; the marker is written back, so the folder is
    an incomplete download (not a model, not a folder without weights)."""
    _listed_late(m, monkeypatch, [])
    d = m.vllm / "qwen3"
    real = m.models.hf_download.forget_record

    def copy_in(folder):
        if what == "empty subfolder":
            (d / "sub").mkdir()
        else:
            (d / "config.json").write_text("{}" if what == "file" else "")
        real(folder)
    monkeypatch.setattr(m.models.hf_download, "forget_record", copy_in)
    assert m.client.post("/api/models/vllm/download",
                         json={"repo_id": "Qwen/Qwen3-8B", "local_name": "qwen3"}).status_code == 200
    m.started[-1]()
    s = _status(m)
    assert s["status"] == "error"
    assert s["error"].endswith(m.models.LEFT_OTHER_FILES.format(name="qwen3"))
    assert sorted(p.name for p in d.iterdir()) == sorted(
        [m.models.DOWNLOADING_MARKER, "sub" if what == "empty subfolder" else "config.json"])
    assert (d / m.models.DOWNLOADING_MARKER).read_text() == "Qwen/Qwen3-8B\n"
    local = m.client.get("/api/models/vllm/local").json()
    assert local["incomplete"] == ["qwen3"] and local["models"] == [] and local["not_ready"] == []


def test_a_failed_download_whose_folder_cannot_be_removed_says_so(m, monkeypatch, caplog):
    _listed_late(m, monkeypatch, [])
    d = m.vllm / "qwen3"
    real = Path.rmdir

    def rmdir(self):
        if self == d:
            raise PermissionError(13, "denied")
        return real(self)
    monkeypatch.setattr(Path, "rmdir", rmdir)
    assert m.client.post("/api/models/vllm/download",
                         json={"repo_id": "Qwen/Qwen3-8B", "local_name": "qwen3"}).status_code == 200
    m.started[-1]()
    s = _status(m)
    assert s["error"].endswith(m.models.LEFT_NOT_REMOVED.format(name="qwen3"))
    assert str(m.tmp) not in s["error"] and "denied" not in s["error"]
    assert sorted(p.name for p in d.iterdir()) == [m.models.DOWNLOADING_MARKER]
    assert m.client.get("/api/models/vllm/local").json()["incomplete"] == ["qwen3"]
    assert "could not be removed" in caplog.text



# ── found unnoticed by mutation-pass-5 ───────────────────────────────────────

def test_a_download_while_docker_env_cannot_be_read_is_a_503(m):
    """The token may be in docker/.env: not started without it."""
    from api.envfile import ENV_UNREADABLE
    m.models.ENV_FILE.write_bytes(b"HUGGINGFACE_TOKEN=caf\xe9\n")
    r = m.client.post("/api/models/vllm/download",
                      json={"repo_id": "Qwen/Qwen3-8B", "local_name": "q"})
    assert r.status_code == 503, r.text
    assert r.json() == {"detail": {"message": ENV_UNREADABLE}}
    assert m.started == [] and not (m.vllm / "q").exists()


def test_a_folder_gone_while_it_is_listed_is_not_named_unreadable(m, monkeypatch):
    _model(m.models_root / "run1")
    gone = m.models_root / "extra" / "gone"
    gone.mkdir(parents=True)
    real = Path.iterdir

    def iterdir(self):
        if self == gone:
            raise FileNotFoundError(2, "No such file or directory")
        return real(self)
    monkeypatch.setattr(Path, "iterdir", iterdir)
    r = m.client.get("/api/models/local")
    assert r.status_code == 200, r.text
    assert [x["name"] for x in r.json()["models"]] == ["run1"]
    assert r.json()["skipped"] == []


def test_a_root_that_cannot_be_looked_at_is_named_and_the_rest_listed(m, monkeypatch):
    """A folder above the checkpoints root that cannot be searched."""
    _model(m.models_root / "run1")
    checkpoints = m.models.CHECKPOINTS_ROOT
    real = Path.is_dir

    def is_dir(self):
        if self == checkpoints:
            raise PermissionError(13, "Permission denied")
        return real(self)
    monkeypatch.setattr(Path, "is_dir", is_dir)
    r = m.client.get("/api/models/local")
    assert r.status_code == 200, r.text
    assert [x["name"] for x in r.json()["models"]] == ["run1"]
    assert r.json()["skipped"] == [{"name": "checkpoints", "reason": m.models.SKIP_UNREADABLE}]


def test_models_vllm_that_can_be_listed_but_not_searched_is_a_503_on_every_route(m, monkeypatch):
    """Read permission without search (chmod a-x): its names can be listed, the
    entries cannot be reached. Every route says so, as for one that cannot be listed."""
    _model(m.vllm / "qwen")
    vllm = m.vllm

    def denied(real):
        def call(path, *args, **kwargs):
            if Path(os.fspath(path)).parent == vllm:
                raise PermissionError(13, "Permission denied")
            return real(path, *args, **kwargs)
        return call
    monkeypatch.setattr(os, "lstat", denied(os.lstat))
    monkeypatch.setattr(os, "stat", denied(os.stat))
    _assert_unreadable_answers(m)


def test_a_delete_makes_the_docker_client_when_there_is_none_yet(m, monkeypatch):
    """Whether a container serves the download is asked of Docker on demand."""
    from api import runtime, services
    half = m.vllm / "half"
    half.mkdir()
    (half / m.models.DOWNLOADING_MARKER).write_text("Qwen/Qwen3-8B\n")
    monkeypatch.setattr(services, "docker_client", None)
    no_containers = types.SimpleNamespace(containers=types.SimpleNamespace(list=lambda: []))
    monkeypatch.setattr(runtime, "shared_client", lambda: no_containers)

    r = m.client.delete("/api/models/vllm/incomplete/half")

    assert r.status_code == 200, r.text
    assert not half.exists()


def test_register_of_a_link_loop_says_so(m, symlinks):
    m.models_root.mkdir(parents=True, exist_ok=True)
    loop = m.models_root / "loop"
    loop.symlink_to("loop", target_is_directory=True)

    r = m.client.post("/api/models/local/register", json={"path": str(loop), "name": "loop"})

    assert r.status_code == 400, r.text
    assert r.json() == {"detail": {"message": f"The path {m.models.SKIP_LOOP}"}}


def test_a_link_through_a_file_is_a_broken_link(m, symlinks):
    """Not "cannot be read; check its permissions": nothing is there to read."""
    _model(m.vllm / "qwen")
    (m.tmp / "a-file").write_text("x")
    (m.vllm / "through").symlink_to(m.tmp / "a-file" / "model", target_is_directory=True)

    r = m.client.get("/api/models/vllm/local")

    assert r.status_code == 200, r.text
    assert [x["name"] for x in r.json()["models"]] == ["qwen"]
    assert r.json()["skipped"] == [{"name": "through", "reason": m.models.SKIP_BROKEN}]


def test_a_file_beside_the_models_is_neither_listed_nor_skipped(m):
    _model(m.vllm / "qwen")
    (m.vllm / "README.txt").write_text("notes")

    r = m.client.get("/api/models/vllm/local")

    assert r.status_code == 200, r.text
    assert [x["name"] for x in r.json()["models"]] == ["qwen"]
    assert r.json()["skipped"] == []


def test_an_entry_that_fails_while_it_is_sized_is_skipped_and_the_rest_listed(m, monkeypatch):
    _model(m.vllm / "qwen")
    _model(m.vllm / "odd")
    real = m.models._dir_size_gb

    def size(d):
        if d.name == "odd":
            raise PermissionError(13, "Permission denied")
        return real(d)
    monkeypatch.setattr(m.models, "_dir_size_gb", size)

    r = m.client.get("/api/models/vllm/local")

    assert r.status_code == 200, r.text
    assert [x["name"] for x in r.json()["models"]] == ["qwen"]
    assert r.json()["skipped"] == [{"name": "odd", "reason": m.models.SKIP_UNREADABLE}]


def test_the_clean_up_does_not_reach_through_a_link_to_a_folder_outside(m, symlinks):
    """A sub-folder of the download swapped for a link: what is behind it stays."""
    d = m.vllm / "new"
    d.mkdir()
    (d / m.models.DOWNLOADING_MARKER).write_text("Qwen/Qwen3-8B\n")
    outside = m.tmp / "outside"
    outside.mkdir()
    (outside / "__init__.py").write_text("")
    (d / "sub").symlink_to(outside, target_is_directory=True)

    m.models._remove_new_folder(d, "Qwen/Qwen3-8B", [d / "sub", d / "sub" / "__init__.py"])

    assert (outside / "__init__.py").exists()
    assert (d / "sub").is_symlink()


def test_a_failed_download_leaves_a_folder_swapped_for_a_link_alone(m, symlinks):
    target = m.tmp / "elsewhere"
    target.mkdir()
    (target / m.models.DOWNLOADING_MARKER).write_text("Qwen/Qwen3-8B\n")
    dest = m.vllm / "new"
    dest.symlink_to(target, target_is_directory=True)

    assert m.models._leave_failed(dest, "Qwen/Qwen3-8B", created=True) is None
    assert dest.is_symlink() and (target / m.models.DOWNLOADING_MARKER).exists()
