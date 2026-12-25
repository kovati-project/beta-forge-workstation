"""
#361: Hugging Face downloads report progress and can be cancelled.

Nothing here reaches the network: the Hub's file list is replaced and file
bytes come from an ``httpx.MockTransport``.
"""

import hashlib
import sys
import types
from pathlib import Path

import httpx
import pytest

hf_download = None   # api.hf_download, imported once main_module has set the env


@pytest.fixture(autouse=True)
def _hf_download_module(main_module):
    global hf_download
    from api import hf_download as module
    hf_download = module

CONFIG = b'{"architectures": ["X"]}'
WEIGHTS = bytes(range(256)) * 4          # 1 KiB
FILES = {"config.json": CONFIG, "model.safetensors": WEIGHTS}


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _blob_id(data):
    """git's blob id, what the Hub lists for a non-LFS file."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _remote(files=FILES, lfs=("model.safetensors",)):
    return [hf_download.RemoteFile(p, len(b), _sha(b) if p in lfs else None,
                                   None if p in lfs else _blob_id(b))
            for p, b in files.items()]


class Server:
    """Serves FILES at .../resolve/main/<path>, honouring Range. ``hook(path,
    index)`` runs before each chunk of the body is handed out."""

    def __init__(self, files=FILES, chunk=64, honour_range=True):
        self.files = dict(files)
        self.chunk = chunk
        self.honour_range = honour_range
        self.requests = []
        self.hook = None

    def __call__(self, request):
        self.requests.append(request)
        path = request.url.path.split("/resolve/main/", 1)[1]
        data = self.files.get(path)
        if data is None:
            return httpx.Response(404)
        start, status = 0, 200
        rng = request.headers.get("range")
        if rng and self.honour_range:
            start, status = int(rng.split("=")[1].rstrip("-")), 206
        body = data[start:]

        def stream():
            for i in range(0, len(body), self.chunk):
                if self.hook:
                    self.hook(path, i)
                yield body[i:i + self.chunk]
        return httpx.Response(status, content=stream())


@pytest.fixture
def small_chunks(monkeypatch):
    monkeypatch.setattr(hf_download, "CHUNK_SIZE", 64)


def _http(server, token=None):
    return hf_download.client(token, transport=httpx.MockTransport(server))


class _Never:
    def is_set(self):
        return False


# ── fetch_file ───────────────────────────────────────────────────────────────

def test_fetch_file_writes_the_file_and_reports_bytes(tmp_path, small_chunks):
    server, seen = Server(), []
    rf = _remote()[1]
    with _http(server) as http:
        hf_download.fetch_file(http, "o/m", rf, tmp_path, _Never(), seen.append)
    assert (tmp_path / "model.safetensors").read_bytes() == WEIGHTS
    assert not (tmp_path / "model.safetensors.incomplete").exists()
    assert seen[0] == 0 and seen[-1] == len(WEIGHTS) and seen == sorted(seen)
    assert len(seen) > 2                  # progress per chunk, not only at the end


def test_fetch_file_writes_nested_paths_inside_dest(tmp_path):
    files = {"sub/dir/tokenizer.json": b"{}"}
    with _http(Server(files)) as http:
        hf_download.fetch_file(http, "o/m", _remote(files, lfs=())[0], tmp_path,
                               _Never(), lambda n: None)
    assert (tmp_path / "sub" / "dir" / "tokenizer.json").read_bytes() == b"{}"


def test_checksum_mismatch_leaves_no_file(tmp_path):
    rf = hf_download.RemoteFile("model.safetensors", len(WEIGHTS), "0" * 64)
    with _http(Server()) as http, pytest.raises(hf_download.DownloadError, match="checksum"):
        hf_download.fetch_file(http, "o/m", rf, tmp_path, _Never(), lambda n: None)
    assert list(tmp_path.iterdir()) == []


def test_short_body_never_gets_the_real_name(tmp_path):
    server = Server({"model.safetensors": WEIGHTS[:100]})
    rf = _remote()[1]
    with _http(server) as http, pytest.raises(hf_download.DownloadError, match="100 of 1024"):
        hf_download.fetch_file(http, "o/m", rf, tmp_path, _Never(), lambda n: None)
    assert not (tmp_path / "model.safetensors").exists()
    # Kept to resume from, under a name nothing treats as a model file.
    assert (tmp_path / "model.safetensors.incomplete").stat().st_size == 100


def test_partial_file_is_resumed_with_a_range_request(tmp_path, small_chunks):
    (tmp_path / "model.safetensors.incomplete").write_bytes(WEIGHTS[:300])
    server, seen = Server(), []
    with _http(server) as http:
        hf_download.fetch_file(http, "o/m", _remote()[1], tmp_path, _Never(), seen.append)
    assert server.requests[0].headers["range"] == "bytes=300-"
    assert (tmp_path / "model.safetensors").read_bytes() == WEIGHTS
    assert seen[0] == 300 and seen[-1] == len(WEIGHTS)


def test_refused_range_starts_the_file_again(tmp_path):
    (tmp_path / "model.safetensors.incomplete").write_bytes(b"x" * 300)   # not even the right bytes
    server, seen = Server(honour_range=False), []
    with _http(server) as http:
        hf_download.fetch_file(http, "o/m", _remote()[1], tmp_path, _Never(), seen.append)
    assert (tmp_path / "model.safetensors").read_bytes() == WEIGHTS
    assert 0 in seen[1:3]                 # progress went back to 0 before counting up


def test_finished_file_is_not_fetched_again(tmp_path):
    (tmp_path / "model.safetensors").write_bytes(WEIGHTS)
    server, seen = Server(), []
    with _http(server) as http:
        hf_download.fetch_file(http, "o/m", _remote()[1], tmp_path, _Never(), seen.append)
    assert server.requests == [] and seen == [len(WEIGHTS)]


def test_blob_id_matches_git():
    # `printf 'hello\n' | git hash-object --stdin`
    assert _blob_id(b"hello\n") == "ce013625030ba8dba906f756967f9e9ca394464a"


@pytest.mark.parametrize("name", ["model.safetensors", "config.json"])   # LFS, non-LFS
def test_same_size_file_from_another_revision_is_fetched_again(tmp_path, name):
    """A re-download after the repo changed must not keep old weights only
    because they have the same size (#361 review)."""
    data = FILES[name]
    stale = bytes([data[0] ^ 1]) + data[1:]
    (tmp_path / name).write_bytes(stale)
    rf = next(f for f in _remote() if f.path == name)
    server = Server()
    with _http(server) as http:
        hf_download.fetch_file(http, "o/m", rf, tmp_path, _Never(), lambda n: None)
    assert len(server.requests) == 1
    assert (tmp_path / name).read_bytes() == data


def test_non_lfs_file_with_a_wrong_blob_id_is_not_kept(tmp_path):
    rf = hf_download.RemoteFile("config.json", len(CONFIG), None, "0" * 40)
    with _http(Server()) as http, pytest.raises(hf_download.DownloadError, match="checksum"):
        hf_download.fetch_file(http, "o/m", rf, tmp_path, _Never(), lambda n: None)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", ["model.safetensors", "config.json"])
def test_partial_file_from_another_revision_is_not_completed(tmp_path, name):
    """A resumed .incomplete whose first bytes are from an older revision
    fails the hash check and the whole file is fetched again."""
    data = FILES[name]
    (tmp_path / (name + ".incomplete")).write_bytes(b"\xff" * (len(data) // 2))
    rf = next(f for f in _remote() if f.path == name)
    server = Server()
    with _http(server) as http:
        hf_download.fetch_file(http, "o/m", rf, tmp_path, _Never(), lambda n: None)
    assert [r.headers.get("range") for r in server.requests] == [f"bytes={len(data) // 2}-", None]
    assert (tmp_path / name).read_bytes() == data
    assert not (tmp_path / (name + ".incomplete")).exists()


def test_checking_a_finished_file_can_be_cancelled(tmp_path):
    (tmp_path / "model.safetensors").write_bytes(WEIGHTS)

    class Now:
        def is_set(self):
            return True
    with _http(Server()) as http, pytest.raises(hf_download.Cancelled):
        hf_download.fetch_file(http, "o/m", _remote()[1], tmp_path, Now(), lambda n: None)


EMPTY_BLOB_ID = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"   # git hash-object /dev/null


@pytest.mark.parametrize("rf", [
    {"blob_id": EMPTY_BLOB_ID},                          # non-LFS
    {"sha256": hashlib.sha256(b"").hexdigest()},         # LFS
], ids=["blob", "lfs"])
def test_empty_file_is_created_verified_and_then_skipped(tmp_path, rf):
    """A zero-byte repo file used to fail the whole download: nothing created
    the partial file, so the check after it raised FileNotFoundError."""
    rf = hf_download.RemoteFile("pkg/__init__.py", 0, rf.get("sha256"), rf.get("blob_id"))
    server, seen = Server({"pkg/__init__.py": b""}), []
    with _http(server) as http:
        hf_download.fetch_file(http, "o/m", rf, tmp_path, _Never(), seen.append)
    target = tmp_path / "pkg" / "__init__.py"
    assert target.is_file() and target.read_bytes() == b""
    assert not (tmp_path / "pkg" / "__init__.py.incomplete").exists()
    assert all("range" not in r.headers for r in server.requests)
    assert seen[-1] == 0

    server.requests.clear()
    with _http(server) as http:
        hf_download.fetch_file(http, "o/m", rf, tmp_path, _Never(), seen.append)
    assert server.requests == []                 # second run: skipped


def test_empty_file_with_a_wrong_blob_id_is_refused(tmp_path):
    rf = hf_download.RemoteFile("__init__.py", 0, None, "0" * 40)
    with _http(Server({"__init__.py": b""})) as http, \
            pytest.raises(hf_download.DownloadError, match="checksum"):
        hf_download.fetch_file(http, "o/m", rf, tmp_path, _Never(), lambda n: None)
    assert list(tmp_path.iterdir()) == []


def test_token_goes_to_the_hub_but_not_to_a_redirect_target(tmp_path):
    seen = {}

    def handler(request):
        seen[request.url.host] = request.headers.get("authorization")
        if request.url.host == "huggingface.co":
            return httpx.Response(302, headers={"location": "https://cdn.example/blob"})
        return httpx.Response(200, content=WEIGHTS)

    with hf_download.client("hf_secret", transport=httpx.MockTransport(handler)) as http:
        hf_download.fetch_file(http, "o/m", _remote()[1], tmp_path, _Never(), lambda n: None)
    assert seen == {"huggingface.co": "Bearer hf_secret", "cdn.example": None}


def test_http_errors_are_described_without_host_paths():
    resp = httpx.Response(403, request=httpx.Request("GET", "https://huggingface.co/x"))
    msg = hf_download.describe_error(httpx.HTTPStatusError("", request=resp.request, response=resp))
    assert "HTTP 403" in msg and "HUGGINGFACE_TOKEN" in msg
    # Without a token the Hub answers 401 for a missing repo as well.
    resp = httpx.Response(401, request=resp.request)
    msg = hf_download.describe_error(httpx.HTTPStatusError("", request=resp.request, response=resp))
    assert "may not exist" in msg and "gated" in msg
    err = OSError(28, "No space left on device", "/data/models/vllm/x/model.safetensors")
    assert "/data" not in hf_download.describe_error(err)
    assert "/data" not in hf_download.describe_error(RuntimeError("/data/models/vllm/x"))


# ── list_files ───────────────────────────────────────────────────────────────

def _fake_hub(monkeypatch, entries):
    hub = types.ModuleType("huggingface_hub")

    class HfApi:
        def __init__(self, token=None):
            self.token = token

        def list_repo_tree(self, repo_id, recursive, revision):
            assert recursive and revision == "main"
            return entries
    hub.HfApi = HfApi
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)


def test_list_files_skips_folders_and_gguf_and_reads_lfs_hashes(monkeypatch):
    ns = types.SimpleNamespace
    _fake_hub(monkeypatch, [
        ns(path="sub"),                                                   # folder: no size
        ns(path="config.json", size=10, lfs=None, blob_id="12" * 20),
        ns(path="model.safetensors", size=1024, lfs=ns(sha256="ab" * 32)),
        ns(path="model-q4.gguf", size=999, lfs={"sha256": "cd" * 32}),
        ns(path="sub/tok.json", size=3, lfs={"sha256": "ef" * 32}),
    ])
    assert hf_download.list_files("o/m", None) == [
        hf_download.RemoteFile("config.json", 10, None, "12" * 20),
        hf_download.RemoteFile("model.safetensors", 1024, "ab" * 32),
        hf_download.RemoteFile("sub/tok.json", 3, "ef" * 32),
    ]


@pytest.mark.parametrize("bad", ["../x", "/etc/passwd", "a/../../b", "a\\b", "a//b"])
def test_list_files_refuses_paths_that_leave_the_model_dir(monkeypatch, bad):
    _fake_hub(monkeypatch, [types.SimpleNamespace(path=bad, size=1, lfs=None)])
    with pytest.raises(hf_download.DownloadError):
        hf_download.list_files("o/m", None)


# ── API: progress and cancel ─────────────────────────────────────────────────

@pytest.fixture
def dl(api, monkeypatch, tmp_path, small_chunks):
    from api import activity, models
    vllm = tmp_path / "data" / "models" / "vllm"
    vllm.mkdir(parents=True)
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
    server = Server()
    monkeypatch.setattr(hf_download, "list_files", lambda repo_id, token: _remote())
    real_client = hf_download.client
    monkeypatch.setattr(hf_download, "client",
                        lambda token: real_client(token, transport=httpx.MockTransport(server)))
    activity.activity_log.clear()
    return types.SimpleNamespace(client=api.client, models=models, vllm=vllm, server=server,
                                 started=started, activity=activity)


def _start(dl, local_name="qwen3", **extra):
    r = dl.client.post("/api/models/vllm/download",
                       json={"repo_id": "Qwen/Qwen3-8B", "local_name": local_name, **extra})
    assert r.status_code == 200, r.text
    return dl.started[-1]


def _status(dl):
    return dl.client.get("/api/models/vllm/download/status").json()


def test_status_reports_bytes_and_files_while_running_and_when_done(dl):
    run = _start(dl)
    assert _status(dl)["phase"] == "listing" and _status(dl)["percent"] is None

    mid = []
    dl.server.hook = lambda path, i: (path == "model.safetensors" and i == 512
                                      and mid.append(_status(dl)))
    run()

    s = mid[0]
    assert s["status"] == "running" and s["phase"] == "downloading"
    assert s["bytes_total"] == len(CONFIG) + len(WEIGHTS) and s["files_total"] == 2
    assert s["files_done"] == 1 and s["current_file"] == "model.safetensors"
    assert s["bytes_done"] == len(CONFIG) + 512
    assert 0 < s["percent"] < 100
    assert s["files"][1] == {"path": "model.safetensors", "size": len(WEIGHTS),
                             "bytes_done": 512, "done": False}

    s = _status(dl)
    assert s["status"] == "done" and s["percent"] == 100.0 and s["files_done"] == 2
    assert s["bytes_done"] == s["bytes_total"] and s["current_file"] is None
    assert all(f["done"] for f in s["files"])
    model = dl.vllm / "qwen3"
    assert (model / "model.safetensors").read_bytes() == WEIGHTS
    assert not (model / dl.models.DOWNLOADING_MARKER).exists()
    assert "downloaded Qwen/Qwen3-8B as qwen3" in dl.activity.activity_log[0]["detail"]


def test_repo_of_only_empty_files_finishes_at_100_percent(dl, monkeypatch):
    monkeypatch.setattr(hf_download, "list_files", lambda repo_id, token: [
        hf_download.RemoteFile("__init__.py", 0, None, EMPTY_BLOB_ID)])
    _start(dl)()
    s = _status(dl)
    assert s["status"] == "done", s
    assert s["bytes_total"] == 0 and s["percent"] == 100.0 and s["files_done"] == 1
    assert (dl.vllm / "qwen3" / "__init__.py").read_bytes() == b""


def test_cancel_stops_the_download_and_removes_the_directory_it_created(dl):
    run = _start(dl)
    answers = []

    def cancel_midway(path, i):
        if path == "model.safetensors" and i == 256:
            answers.append(dl.client.post("/api/models/vllm/download/cancel"))
            answers.append(_status(dl)["status"])
    dl.server.hook = cancel_midway
    run()

    assert answers[0].status_code == 200 and answers[0].json()["status"] == "cancelling"
    assert answers[1] == "cancelling"
    assert _status(dl)["status"] == "cancelled"
    assert not (dl.vllm / "qwen3").exists()
    assert "cancelled" in dl.activity.activity_log[0]["detail"]
    # A new download can start.
    assert dl.client.post("/api/models/vllm/download",
                          json={"repo_id": "Qwen/Qwen3-8B", "local_name": "qwen3"}).status_code == 200


def test_cancel_into_an_existing_directory_keeps_it_marked_incomplete(dl):
    model = dl.vllm / "qwen3"
    model.mkdir()
    (model / "README.md").write_text("mine")
    # A complete directory is only downloaded into on request (#398).
    run = _start(dl, overwrite=True)
    dl.server.hook = lambda path, i: (
        path == "model.safetensors" and i == 256
        and dl.client.post("/api/models/vllm/download/cancel"))
    run()

    assert _status(dl)["status"] == "cancelled"
    assert (model / "README.md").read_text() == "mine"
    assert (model / dl.models.DOWNLOADING_MARKER).exists()
    assert not (model / "model.safetensors").exists()
    assert not any(p.name.endswith(".incomplete") for p in model.rglob("*"))
    local = dl.client.get("/api/models/vllm/local").json()
    assert local["incomplete"] == ["qwen3"] and local["models"] == []


def test_cancel_without_a_download_is_refused(dl):
    r = dl.client.post("/api/models/vllm/download/cancel")
    assert r.status_code == 409, r.text
    run = _start(dl)
    run()
    assert dl.client.post("/api/models/vllm/download/cancel").status_code == 409


def test_a_second_download_is_refused_while_one_is_cancelling(dl):
    _start(dl)
    assert dl.client.post("/api/models/vllm/download/cancel").status_code == 200
    r = dl.client.post("/api/models/vllm/download",
                       json={"repo_id": "Qwen/Qwen3-8B", "local_name": "other"})
    assert r.status_code == 409


def test_failed_download_reports_a_message_without_host_paths(dl, monkeypatch):
    def full_disk(*a, **kw):
        raise OSError(28, "No space left on device", str(dl.vllm / "qwen3" / "x"))
    monkeypatch.setattr(hf_download, "fetch_file", full_disk)
    _start(dl)()
    s = _status(dl)
    assert s["status"] == "error"
    assert "OSError" in s["error"] and str(dl.vllm) not in s["error"]
    assert str(dl.vllm) not in dl.activity.activity_log[0]["detail"]


def test_cancel_is_admin_only(dl):
    from api import access
    assert any("/api/models/vllm/download/cancel".startswith(p)
               for p in access.ADMIN_WRITE_PREFIXES)
