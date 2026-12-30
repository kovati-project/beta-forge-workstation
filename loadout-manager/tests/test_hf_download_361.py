"""
#361: Hugging Face downloads report progress and can be cancelled.

Nothing here reaches the network: the Hub's file list is replaced and file
bytes come from an ``httpx.MockTransport``.
"""

import asyncio
import errno
import hashlib
import json
import os
import shutil
import sys
import threading
import types
from pathlib import Path

import httpx
import huggingface_hub.errors
import pytest
import requests
import urllib3.exceptions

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


def test_a_fresh_download_with_a_wrong_checksum_is_not_fetched_twice(tmp_path):
    rf = hf_download.RemoteFile("model.safetensors", len(WEIGHTS), "0" * 64)
    server = Server()
    with _http(server) as http, pytest.raises(hf_download.DownloadError, match="checksum"):
        hf_download.fetch_file(http, "o/m", rf, tmp_path, _Never(), lambda n: None)
    assert len(server.requests) == 1


@pytest.mark.parametrize("partial,ranges", [
    (WEIGHTS + b"left over", [None]),                       # longer than the file
    (WEIGHTS, []),                                          # all there: only checked
    (b"x" * len(WEIGHTS), [None]),                          # all there, wrong content
], ids=["too long", "complete", "complete but wrong"])
def test_a_partial_file_that_cannot_be_appended_to(tmp_path, partial, ranges):
    (tmp_path / "model.safetensors.incomplete").write_bytes(partial)
    server = Server()
    with _http(server) as http:
        hf_download.fetch_file(http, "o/m", _remote()[1], tmp_path, _Never(), lambda n: None)
    assert [r.headers.get("range") for r in server.requests] == ranges
    assert (tmp_path / "model.safetensors").read_bytes() == WEIGHTS


def test_cancel_stops_a_file_in_the_middle(tmp_path, small_chunks):
    cancel, seen = threading.Event(), []

    def progress(n):
        seen.append(n)
        if n:
            cancel.set()
    with _http(Server()) as http, pytest.raises(hf_download.Cancelled):
        hf_download.fetch_file(http, "o/m", _remote()[1], tmp_path, cancel, progress)
    assert seen == [0, 64]
    assert not (tmp_path / "model.safetensors").exists()


def test_a_link_under_the_files_name_is_replaced_not_trusted(tmp_path, symlinks):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_bytes(WEIGHTS)
    dest = tmp_path / "model"
    dest.mkdir()
    (dest / "model.safetensors").symlink_to(elsewhere)
    with _http(Server()) as http:
        hf_download.fetch_file(http, "o/m", _remote()[1], dest, _Never(), lambda n: None)
    assert not (dest / "model.safetensors").is_symlink()
    assert (dest / "model.safetensors").read_bytes() == WEIGHTS
    assert elsewhere.read_bytes() == WEIGHTS


@pytest.mark.parametrize("on_disk,fetched", [(WEIGHTS, 0), (WEIGHTS[:10], 1)],
                         ids=["same size", "other size"])
def test_a_file_the_hub_gives_no_hash_for_is_judged_by_its_size(tmp_path, on_disk, fetched):
    (tmp_path / "model.safetensors").write_bytes(on_disk)
    rf = hf_download.RemoteFile("model.safetensors", len(WEIGHTS))
    server = Server()
    with _http(server) as http:
        hf_download.fetch_file(http, "o/m", rf, tmp_path, _Never(), lambda n: None)
    assert len(server.requests) == fetched
    assert (tmp_path / "model.safetensors").read_bytes() == WEIGHTS


def test_a_wrong_size_file_and_an_oversize_partial_count_whole(tmp_path):
    files = [hf_download.RemoteFile("a", 3000), hf_download.RemoteFile("b", 5000)]
    (tmp_path / "a").write_bytes(b"x" * 10)
    (tmp_path / "b.incomplete").write_bytes(b"x" * 6000)
    assert hf_download.bytes_to_fetch(files, tmp_path) == 8000


@pytest.mark.parametrize("status,says,not_said", [
    (403, "HUGGINGFACE_TOKEN", "HTTP 404"),
    (404, "no such repo or file", "HUGGINGFACE_TOKEN"),
])
def test_a_refused_file_request_says_why(tmp_path, status, says, not_said):
    with _http(lambda request: httpx.Response(status)) as http, \
            pytest.raises(hf_download.DownloadError) as caught:
        hf_download.fetch_file(http, "o/m", _remote()[1], tmp_path, _Never(), lambda n: None)
    assert says in str(caught.value) and not_said not in str(caught.value)


def test_an_unusable_redirect_address_is_not_quoted(tmp_path):
    def handler(request):
        raise httpx.InvalidURL("bad address https://cdn.example/blob?sig=placeholder")

    with _http(handler) as http, pytest.raises(hf_download.DownloadError) as caught:
        hf_download.fetch_file(http, "o/m", _remote()[1], tmp_path, _Never(), lambda n: None)
    assert "cdn.example" not in str(caught.value)


def test_without_a_token_no_authorization_is_sent(tmp_path):
    server = Server()
    with _http(server) as http:
        hf_download.fetch_file(http, "o/m", _remote()[1], tmp_path, _Never(), lambda n: None)
    assert "authorization" not in server.requests[0].headers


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


@pytest.mark.parametrize("error", [
    requests.ConnectionError(),
    urllib3.exceptions.ProtocolError(),
    huggingface_hub.errors.OfflineModeIsEnabled(),
], ids=["requests", "urllib3", "huggingface_hub"])
def test_a_hub_library_error_is_not_reported_as_a_disk_problem(error):
    """Some of these are OSErrors too."""
    msg = hf_download.describe_error(error)
    assert msg.startswith("Network error talking to Hugging Face"), msg


# ── list_files ───────────────────────────────────────────────────────────────

def _tree_json(entries):
    """``entries`` (path, size, lfs as a namespace or dict with sha256, blob_id)
    as the Hub's tree listing sends them."""
    out = []
    for e in entries:
        size = getattr(e, "size", None)
        if size is None:
            out.append({"type": "directory", "path": e.path, "oid": "0" * 40})
            continue
        item = {"type": "file", "path": e.path, "size": size}
        if getattr(e, "blob_id", None):
            item["oid"] = e.blob_id
        lfs = getattr(e, "lfs", None)
        sha = lfs.get("sha256") if isinstance(lfs, dict) else getattr(lfs, "sha256", None)
        if sha:
            item["lfs"] = {"oid": sha, "size": size, "pointerSize": 134}
        out.append(item)
    return out


def _fake_hub(monkeypatch, entries, tokens=None, requests=None):
    """A Hub whose tree listing of any repo is ``entries``."""
    def tree(request):
        if requests is not None:
            requests.append(request)
        if tokens is not None:
            auth = request.headers.get("authorization")
            tokens.append(auth.removeprefix("Bearer ") if auth else None)
        assert request.url.path.endswith("/tree/main")
        assert request.url.params["recursive"] == "true"
        return httpx.Response(200, json=_tree_json(entries))
    _list_hub(monkeypatch, tree)


def _list_hub(monkeypatch, handler):
    """The listing's requests go to ``handler`` (a MockTransport handler)."""
    monkeypatch.setattr(hf_download, "_list_client", lambda token: hf_download._new_client(
        token, httpx.Timeout(10.0), httpx.MockTransport(handler)))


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


def test_the_file_list_is_asked_for_with_the_token(monkeypatch):
    """A gated or private repo cannot be listed without it."""
    tokens = []
    _fake_hub(monkeypatch, [], tokens)
    assert hf_download.list_files("o/m", "hf_placeholder") == []
    assert tokens == ["hf_placeholder"]


@pytest.mark.parametrize("bad", ["../x", "/etc/passwd", "a/../../b", "a\\b", "a//b", "a\x00b"])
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
    real_list_files = hf_download.list_files
    monkeypatch.setattr(hf_download, "list_files", lambda repo_id, token, **_: _remote())
    real_client = hf_download.client
    monkeypatch.setattr(hf_download, "client",
                        lambda token: real_client(token, transport=httpx.MockTransport(server)))
    activity.activity_log.clear()
    return types.SimpleNamespace(client=api.client, models=models, vllm=vllm, server=server,
                                 started=started, activity=activity,
                                 real_list_files=real_list_files)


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
    monkeypatch.setattr(hf_download, "list_files", lambda repo_id, token, **_: [
        hf_download.RemoteFile("__init__.py", 0, None, EMPTY_BLOB_ID)])
    _start(dl)()
    s = _status(dl)
    assert s["status"] == "done", s
    assert s["bytes_total"] == 0 and s["percent"] == 100.0 and s["files_done"] == 1
    assert (dl.vllm / "qwen3" / "__init__.py").read_bytes() == b""


def _cancel_at(dl, name, byte, seen=None):
    """A server hook that cancels the download as ``name`` reaches ``byte``."""
    def hook(path, i):
        if path == name and i == byte:
            answer = dl.client.post("/api/models/vllm/download/cancel")
            if seen is not None:
                seen.append((answer, _status(dl)["status"]))
    dl.server.hook = hook


def test_cancel_keeps_the_finished_files_and_the_partial_one(dl, idle_docker):
    run = _start(dl)
    seen = []
    _cancel_at(dl, "model.safetensors", 256, seen)
    run()

    answer, then = seen[0]
    assert answer.status_code == 200 and then == "cancelling"
    assert answer.json() == {"status": "cancelling", "repo_id": REPO, "local_name": "qwen3"}
    model = dl.vllm / "qwen3"
    assert (model / "config.json").read_bytes() == CONFIG
    assert (model / "model.safetensors.incomplete").read_bytes() == WEIGHTS[:256]
    assert not (model / "model.safetensors").exists()
    assert (model / dl.models.DOWNLOADING_MARKER).read_text() == REPO + "\n"

    s = _status(dl)
    assert s["status"] == "cancelled" and s["unfinished"] is True, s
    assert s["kept_bytes"] == len(CONFIG) + 256
    assert "kept as qwen3" in dl.activity.activity_log[0]["detail"]

    # Listed as unfinished from the disk alone, as after a restart of the manager.
    dl.models._download_state.clear()
    local = _local(dl)
    assert local["incomplete"] == ["qwen3"] and local["models"] == [] and local["not_ready"] == []
    assert local["incomplete_downloads"][0]["repo_id"] == REPO
    r = dl.client.post("/api/models/vllm/activate", json={"slot": "pair-a", "model": "qwen3"})
    assert r.status_code == 409 and "incomplete" in r.text, r.text
    r = _post(dl, repo_id="org/other")
    assert r.status_code == 409 and "incomplete download of " + REPO in r.text, r.text
    assert _delete(dl).status_code == 200 and not model.exists()


def test_a_new_download_carries_on_from_a_cancelled_one(dl):
    run = _start(dl)
    _cancel_at(dl, "model.safetensors", 256)
    run()

    dl.server.hook = None
    dl.server.requests.clear()
    _start(dl)()

    assert _status(dl)["status"] == "done", _status(dl)
    assert [(r.url.path.rsplit("/", 1)[1], r.headers.get("range")) for r in dl.server.requests] == [
        ("model.safetensors", "bytes=256-")]
    model = dl.vllm / "qwen3"
    assert sorted(p.name for p in model.iterdir()) == ["config.json", "model.safetensors"]
    assert (model / "model.safetensors").read_bytes() == WEIGHTS
    assert _status(dl)["notes"] == []
    assert _local(dl)["models"][0]["name"] == "qwen3"


def test_a_cancel_with_only_a_partial_file_keeps_it(dl, monkeypatch):
    monkeypatch.setattr(hf_download, "list_files",
                        lambda repo_id, token, **_: _remote({"model.safetensors": WEIGHTS}))
    run = _start(dl)
    _cancel_at(dl, "model.safetensors", 128)
    run()
    assert (dl.vllm / "qwen3" / "model.safetensors.incomplete").stat().st_size == 128
    s = _status(dl)
    assert s["unfinished"] is True and s["kept_bytes"] == 128, s


def _nothing_left(dl):
    s = _status(dl)
    assert s["status"] == "cancelled", s
    assert s["unfinished"] is False and s["kept_bytes"] is None, s
    assert not (dl.vllm / "qwen3").exists()
    assert "kept" not in dl.activity.activity_log[0]["detail"]
    # The name is free, also for another repo.
    assert _post(dl, repo_id="org/other").status_code == 200


def test_a_cancel_before_the_first_byte_leaves_no_folder(dl):
    run = _start(dl)
    _cancel_at(dl, "config.json", 0)          # its partial file is open and empty
    run()
    _nothing_left(dl)


def test_a_cancel_while_listing_leaves_no_folder(dl):
    run = _start(dl)
    assert dl.client.post("/api/models/vllm/download/cancel").status_code == 200
    run()
    _nothing_left(dl)


def _put_in(d, what):
    if what == "empty file":
        (d / "mine.txt").write_bytes(b"")
    elif what == "empty subfolder":
        (d / "mine").mkdir()
    else:                                           # a link
        (d / "mine").symlink_to(d.parent, target_is_directory=True)


@pytest.mark.parametrize("what", ["empty file", "empty subfolder", "link"])
def test_a_cancel_before_the_first_byte_keeps_what_was_put_in_the_folder(dl, what, request):
    """(models-follow-ups) It was removed with the folder: only the download's
    own files go. #951 holds: the folder stays an unfinished download."""
    if what == "link":
        request.getfixturevalue("symlinks")
    run = _start(dl)
    model = dl.vllm / "qwen3"

    def hook(path, i):
        if path == "config.json" and i == 0:
            _put_in(model, what)
            dl.client.post("/api/models/vllm/download/cancel")
    dl.server.hook = hook
    run()
    s = _status(dl)
    assert s["status"] == "cancelled" and s["unfinished"] is True and s["kept_bytes"] == 0, s
    assert s["folder_note"] == dl.models.LEFT_OTHER_FILES.format(name="qwen3")
    assert "did not write" in dl.activity.activity_log[0]["detail"]
    # The download's own empty partial file and the record went; the marker is back.
    assert sorted(p.name for p in model.iterdir()) == sorted(
        [dl.models.DOWNLOADING_MARKER, "mine.txt" if what == "empty file" else "mine"])
    assert _local(dl)["incomplete"] == ["qwen3"]


def test_a_cancel_before_the_first_byte_removes_its_own_subfolders(dl, monkeypatch):
    files = {"tokenizer/vocab.json": CONFIG, "config.json": CONFIG}
    dl.server.files = dict(files)
    monkeypatch.setattr(hf_download, "list_files", lambda repo_id, token, **_: _remote(files, lfs=()))
    run = _start(dl)
    _cancel_at(dl, "tokenizer/vocab.json", 0)
    run()
    assert _status(dl)["folder_note"] is None
    _nothing_left(dl)


def _with_empty_init(dl, monkeypatch):
    """A repo whose first file is empty, as an empty __init__.py is."""
    files = {"__init__.py": b"", **FILES}
    dl.server.files = dict(files)
    monkeypatch.setattr(hf_download, "list_files", lambda repo_id, token, **_: _remote(files))


def test_a_cancel_after_an_empty_repo_file_leaves_no_folder(dl, monkeypatch):
    """(models-1018-remarks, 3) The empty __init__.py is this download's: it
    goes with the folder, which used to be kept as holding files that the
    download did not write."""
    _with_empty_init(dl, monkeypatch)
    run = _start(dl)
    _cancel_at(dl, "config.json", 0)
    run()
    assert _status(dl)["folder_note"] is None
    _nothing_left(dl)


def test_a_cancel_after_an_empty_repo_file_keeps_only_what_was_put_in(dl, monkeypatch):
    """(models-1018-remarks, 3) The note is true: what this download fetched
    goes, what was copied in stays."""
    _with_empty_init(dl, monkeypatch)
    run = _start(dl)
    model = dl.vllm / "qwen3"

    def hook(path, i):
        if path == "config.json" and i == 0:
            (model / "mine.txt").write_bytes(b"")
            dl.client.post("/api/models/vllm/download/cancel")
    dl.server.hook = hook
    run()
    s = _status(dl)
    assert s["unfinished"] is True and s["kept_bytes"] == 0, s
    assert s["folder_note"] == dl.models.LEFT_OTHER_FILES.format(name="qwen3")
    assert sorted(p.name for p in model.iterdir()) == sorted(
        [dl.models.DOWNLOADING_MARKER, "mine.txt"])


def test_a_cancel_keeps_empty_items_put_in_under_the_repo_s_names(dl, monkeypatch):
    """(models-1018-remarks, 1) An empty folder or an empty partial file that
    someone else put in, with the name of one of the repo's, was removed as the
    download's own. Only what this download made goes."""
    files = {"config.json": CONFIG, "tokenizer/vocab.json": CONFIG,
             "model.safetensors": WEIGHTS}
    dl.server.files = dict(files)
    monkeypatch.setattr(hf_download, "list_files", lambda repo_id, token, **_: _remote(files))
    run = _start(dl)
    model = dl.vllm / "qwen3"

    def hook(path, i):
        if path == "config.json" and i == 0:
            (model / "tokenizer").mkdir()
            (model / "model.safetensors.incomplete").write_bytes(b"")
            dl.client.post("/api/models/vllm/download/cancel")
    dl.server.hook = hook
    run()
    s = _status(dl)
    assert s["unfinished"] is True and s["kept_bytes"] == 0, s
    assert s["folder_note"] == dl.models.LEFT_OTHER_FILES.format(name="qwen3")
    # config.json's own empty partial file went.
    assert sorted(p.name for p in model.iterdir()) == sorted(
        [dl.models.DOWNLOADING_MARKER, "tokenizer", "model.safetensors.incomplete"])
    assert _local(dl)["incomplete"] == ["qwen3"]


def test_a_cancel_keeps_an_empty_folder_the_download_went_into(dl, monkeypatch):
    """(models-1018-remarks, 1) A folder that was put in before the download
    got to it is not the download's, though the download wrote into it. The
    empty __init__.py fetched before is the download's, and goes."""
    files = {"__init__.py": b"", "tokenizer/vocab.json": CONFIG, "config.json": CONFIG}
    dl.server.files = dict(files)
    monkeypatch.setattr(hf_download, "list_files", lambda repo_id, token, **_: _remote(files, lfs=()))
    real = hf_download.fetch_file

    def fetch(http, repo_id, rf, dest, *args):
        if rf.path == "__init__.py":
            (dest / "tokenizer").mkdir()
        return real(http, repo_id, rf, dest, *args)
    monkeypatch.setattr(hf_download, "fetch_file", fetch)
    run = _start(dl)
    _cancel_at(dl, "tokenizer/vocab.json", 0)
    run()
    s = _status(dl)
    assert s["unfinished"] is True and s["kept_bytes"] == 0, s
    assert s["folder_note"] == dl.models.LEFT_OTHER_FILES.format(name="qwen3")
    model = dl.vllm / "qwen3"
    assert sorted(p.name for p in model.iterdir()) == sorted(
        [dl.models.DOWNLOADING_MARKER, "tokenizer"])
    assert list((model / "tokenizer").iterdir()) == []      # its own partial file went


def test_a_file_copied_in_while_the_folder_is_removed_is_kept(dl, monkeypatch):
    """Between the check (nothing downloaded) and the removal: only the
    download's own files are removed, then the folder with rmdir."""
    model = dl.vllm / "qwen3"
    real = hf_download.forget_record

    def copy_in(d):
        (model / "copied.safetensors").write_bytes(b"x" * 10)
        real(d)
    monkeypatch.setattr(hf_download, "forget_record", copy_in)
    run = _start(dl)
    _cancel_at(dl, "config.json", 0)
    run()
    assert (model / "copied.safetensors").read_bytes() == b"x" * 10
    assert (model / dl.models.DOWNLOADING_MARKER).read_text() == REPO + "\n"
    assert not (model / "config.json.incomplete").exists()
    s = _status(dl)
    assert s["unfinished"] is True and s["folder_note"], s
    local = _local(dl)
    assert local["incomplete"] == ["qwen3"] and local["models"] == [] and local["not_ready"] == []


def test_a_folder_whose_rmdir_fails_gets_its_marker_back(dl, monkeypatch, caplog):
    model = dl.vllm / "qwen3"
    real = Path.rmdir

    def rmdir(self):
        if self == model:
            raise PermissionError(13, "Permission denied")
        return real(self)
    monkeypatch.setattr(Path, "rmdir", rmdir)
    run = _start(dl)
    _cancel_at(dl, "config.json", 0)
    run()
    s = _status(dl)
    assert s["unfinished"] is True
    assert s["folder_note"] == dl.models.LEFT_NOT_REMOVED.format(name="qwen3")
    assert sorted(p.name for p in model.iterdir()) == [dl.models.DOWNLOADING_MARKER]
    assert _local(dl)["incomplete"] == ["qwen3"]
    assert "could not be removed" in caplog.text


def test_an_empty_folder_that_cannot_be_removed_stays_listed(dl, monkeypatch, caplog):
    def denied(path, *args):
        raise PermissionError(13, "Permission denied", str(path))
    monkeypatch.setattr(dl.models, "_remove_new_folder", denied)
    run = _start(dl)
    _cancel_at(dl, "config.json", 0)
    run()
    s = _status(dl)
    assert s["status"] == "cancelled" and s["unfinished"] is True and s["kept_bytes"] == 0, s
    assert s["folder_note"] == dl.models.LEFT_NOT_REMOVED.format(name="qwen3")
    assert _local(dl)["incomplete"] == ["qwen3"]
    assert "could not be removed" in caplog.text


def test_a_folder_that_cannot_be_sized_is_not_taken_for_empty(dl, monkeypatch, caplog):
    def denied(d):
        raise PermissionError(13, "Permission denied", str(d))
    monkeypatch.setattr(dl.models, "_downloaded_bytes", denied)
    run = _start(dl)
    _cancel_at(dl, "model.safetensors", 256)
    run()
    s = _status(dl)
    assert s["status"] == "cancelled" and s["unfinished"] is True and s["kept_bytes"] is None, s
    assert (dl.vllm / "qwen3" / "config.json").exists()
    assert "Cannot size" in caplog.text


def test_the_size_of_a_folder_that_cannot_be_read_through_is_an_error(dl, monkeypatch):
    def unreadable(path, onerror=None, **kw):
        onerror(PermissionError(13, "Permission denied", str(path)))
        return iter(())
    monkeypatch.setattr(dl.models.os, "walk", unreadable)
    with pytest.raises(PermissionError):
        dl.models._downloaded_bytes(dl.vllm)


def test_cancel_into_an_existing_directory_keeps_it_marked_incomplete(dl):
    model = dl.vllm / "qwen3"
    model.mkdir()
    (model / "README.md").write_text("mine")
    run = _start(dl, overwrite=True)
    dl.server.hook = lambda path, i: (
        path == "model.safetensors" and i == 256
        and dl.client.post("/api/models/vllm/download/cancel"))
    run()

    assert _status(dl)["status"] == "cancelled"
    assert (model / "README.md").read_text() == "mine"
    assert (model / dl.models.DOWNLOADING_MARKER).exists()
    assert not (model / "model.safetensors").exists()
    assert (model / "model.safetensors.incomplete").stat().st_size == 256
    assert _status(dl)["unfinished"] is True
    local = dl.client.get("/api/models/vllm/local").json()
    assert local["incomplete"] == ["qwen3"] and local["models"] == []


@pytest.mark.parametrize("before", ["nothing", "empty", "finished model", "incomplete download"])
def test_cancel_keeps_the_files_whatever_was_there_before(dl, before):
    """The UI asks before Cancel and tells from ``new_folder`` whether there may
    be older files in the folder."""
    model = dl.vllm / "qwen3"
    if before != "nothing":
        model.mkdir()
    if before in ("finished model", "incomplete download"):
        (model / "README.md").write_text("mine")
        (model / "old.bin.incomplete").write_text("from an earlier try")
    if before == "incomplete download":
        (model / dl.models.DOWNLOADING_MARKER).write_text("Qwen/Qwen3-8B\n")
    r = dl.client.post("/api/models/vllm/download", json={
        "repo_id": "Qwen/Qwen3-8B", "local_name": "qwen3", "overwrite": before == "finished model"})
    assert r.status_code == 200, r.text
    new = before == "nothing"
    assert r.json()["new_folder"] is new and _status(dl)["new_folder"] is new

    finished = []

    def cancel_midway(path, i):
        if path == "model.safetensors" and i == 256:
            finished.append((model / "config.json").read_bytes())
            dl.client.post("/api/models/vllm/download/cancel")
    dl.server.hook = cancel_midway
    dl.started[-1]()

    s = _status(dl)
    assert s["status"] == "cancelled" and s["new_folder"] is new and s["phase"] == "downloading"
    assert finished == [CONFIG]                 # a file was complete when it was cancelled
    assert s["unfinished"] is True
    assert (model / "config.json").read_bytes() == CONFIG
    assert (model / "model.safetensors.incomplete").stat().st_size == 256
    if before in ("finished model", "incomplete download"):
        assert (model / "README.md").read_text() == "mine"
        assert (model / "old.bin.incomplete").exists()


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


@pytest.mark.parametrize("code", [errno.ENOSPC, errno.EDQUOT, errno.EIO],
                         ids=["full", "over quota", "another error"])
def test_failed_download_reports_a_message_without_host_paths(dl, monkeypatch, code):
    from api.errors import DISK_FULL_ADVICE

    def fail(*a, **kw):
        raise OSError(code, os.strerror(code), str(dl.vllm / "qwen3" / "x"))
    monkeypatch.setattr(hf_download, "fetch_file", fail)
    _start(dl)()
    s = _status(dl)
    why = "; see the loadout-manager log" if code == errno.EIO else f". {DISK_FULL_ADVICE}"
    assert (s["status"], s["error"]) == ("error", f"Could not write the model files (OSError){why}")
    assert str(dl.vllm) not in dl.activity.activity_log[0]["detail"]
    assert dl.activity.activity_log[0]["detail"].endswith(s["error"])


def test_cancel_is_admin_only(dl):
    from api import access
    assert any("/api/models/vllm/download/cancel".startswith(p)
               for p in access.ADMIN_WRITE_PREFIXES)


# ── #398: overwrite guard, resume and delete of incomplete downloads ─────────

REPO = "Qwen/Qwen3-8B"


def _post(dl, local_name="qwen3", repo_id=REPO, **extra):
    return dl.client.post("/api/models/vllm/download",
                          json={"repo_id": repo_id, "local_name": local_name, **extra})


def _local(dl):
    return dl.client.get("/api/models/vllm/local").json()


def _model(dl, name="qwen3", marker=None):
    d = dl.vllm / name
    d.mkdir()
    (d / "config.json").write_text("mine")
    (d / "model.safetensors").write_text("mine")
    if marker is not None:
        (d / dl.models.DOWNLOADING_MARKER).write_text(marker + "\n")
    return d


def _delete(dl, name="qwen3"):
    return dl.client.delete(f"/api/models/vllm/incomplete/{name}")


class _Container:
    def __init__(self, name, args):
        self.name, self.attrs = name, {"Args": args}


def _docker(monkeypatch, dl, containers=None, error=None):
    def listing():
        if error:
            raise error
        return containers or []
    monkeypatch.setattr(dl.models.services_api, "docker_client",
                        types.SimpleNamespace(containers=types.SimpleNamespace(list=listing)))


@pytest.fixture
def idle_docker(dl, monkeypatch):
    """A Docker daemon with nothing running."""
    _docker(monkeypatch, dl)


# ── the overwrite guard ──────────────────────────────────────────────────────

def test_a_finished_model_is_not_downloaded_over_without_overwrite(dl):
    d = _model(dl)
    r = _post(dl)
    assert r.status_code == 409 and "already exists" in r.text, r.text
    assert dl.started == [] and _status(dl) == {}
    assert (d / "config.json").read_text() == "mine"
    assert not (d / dl.models.DOWNLOADING_MARKER).exists()


def test_overwrite_true_downloads_into_it(dl):
    d = _model(dl)
    assert _post(dl, overwrite=True).status_code == 200
    dl.started[-1]()
    assert _status(dl)["status"] == "done"
    assert (d / "config.json").read_text() != "mine"


@pytest.mark.parametrize("overwrite", [False, True])
def test_an_incomplete_download_is_refused_for_another_repo(dl, overwrite):
    _model(dl, marker="other/repo")
    r = _post(dl, overwrite=overwrite)
    assert r.status_code == 409 and "other/repo" in r.text, r.text
    assert dl.started == []


def test_an_incomplete_download_resumes_from_its_own_repo(dl):
    d = _model(dl, marker=REPO)
    _start(dl)()
    assert _status(dl)["status"] == "done"
    assert not (d / dl.models.DOWNLOADING_MARKER).exists()


def test_an_incomplete_download_of_an_unknown_repo_is_not_mixed_into(dl):
    _model(dl, marker="")
    r = _post(dl)
    assert r.status_code == 409 and "unknown repo" in r.text, r.text


def test_a_marker_only_directory_takes_any_repo(dl):
    """Left by a mistyped repo id before #398: nothing in it to mix up."""
    (dl.vllm / "qwen3").mkdir()
    (dl.vllm / "qwen3" / dl.models.DOWNLOADING_MARKER).write_text("Qwen/Qwen3-8b-typo\n")
    assert _post(dl).status_code == 200


def test_a_file_in_the_way_is_refused(dl):
    (dl.vllm / "qwen3").write_text("x")
    assert _post(dl).status_code == 409


def _unreachable(monkeypatch):
    def fail(repo_id, token, **_):
        raise OSError("boom")
    monkeypatch.setattr(hf_download, "list_files", fail)


def test_a_failed_listing_leaves_a_finished_model_usable(dl, monkeypatch):
    d = _model(dl)
    _unreachable(monkeypatch)
    assert _post(dl, overwrite=True).status_code == 200
    dl.started[-1]()
    assert _status(dl)["status"] == "error"
    assert not (d / dl.models.DOWNLOADING_MARKER).exists()
    assert [m["name"] for m in _local(dl)["models"]] == ["qwen3"]


def test_a_failed_listing_leaves_no_empty_directory(dl, monkeypatch):
    _unreachable(monkeypatch)
    _start(dl)()
    assert _status(dl)["status"] == "error"
    assert not (dl.vllm / "qwen3").exists()


def test_cancel_before_the_first_file_leaves_a_finished_model_usable(dl):
    # The start lists the repo (free space check); a cancel before the worker
    # has written anything must not mark the finished model incomplete.
    d = _model(dl)
    assert _post(dl, overwrite=True).status_code == 200
    assert dl.client.post("/api/models/vllm/download/cancel").status_code == 200
    dl.started[-1]()
    assert _status(dl)["status"] == "cancelled"
    assert not (d / dl.models.DOWNLOADING_MARKER).exists()


def test_cancel_while_listing_leaves_a_finished_model_usable(dl, monkeypatch):
    # The list could not be had at the start, so the worker lists the repo.
    d = _model(dl)
    remote = hf_download.list_files(REPO, None)
    calls = []

    def cancel_during(repo_id, token, **_):
        calls.append(repo_id)
        if len(calls) == 1:
            raise httpx.ConnectError("no route")
        dl.client.post("/api/models/vllm/download/cancel")
        return remote
    monkeypatch.setattr(hf_download, "list_files", cancel_during)
    assert _post(dl, overwrite=True).status_code == 200
    dl.started[-1]()
    assert _status(dl)["status"] == "cancelled"
    assert not (d / dl.models.DOWNLOADING_MARKER).exists()


# ── incomplete downloads: listed with their repo, and deletable ──────────────

def test_local_lists_incomplete_downloads_with_repo_and_size(dl):
    _model(dl, "half", marker=REPO)
    _model(dl, "junk", marker="not a repo id")
    local = _local(dl)
    assert local["incomplete"] == ["half", "junk"]
    assert local["incomplete_downloads"] == [
        {"name": "half", "repo_id": REPO, "size_gb": 0.0},
        {"name": "junk", "repo_id": None, "size_gb": 0.0},
    ]


def test_delete_removes_an_incomplete_download(dl, idle_docker):
    d = _model(dl, marker=REPO)
    (d / "sub").mkdir()
    (d / "sub" / "x.incomplete").write_text("x")
    r = _delete(dl)
    assert r.status_code == 200, r.text
    assert not d.exists()


def test_delete_refuses_a_finished_model(dl, idle_docker):
    d = _model(dl)
    assert _delete(dl).status_code == 409
    assert (d / "config.json").exists()


def test_delete_refuses_links_slot_names_and_missing_names(dl, tmp_path, idle_docker):
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / dl.models.DOWNLOADING_MARKER).write_text(REPO)
    (dl.vllm / "linked").symlink_to(other, target_is_directory=True)
    (dl.vllm / "current").symlink_to("linked")
    for name in ("linked", "current", "nothing", ".hidden"):
        assert _delete(dl, name).status_code == 404, name
    assert (other / dl.models.DOWNLOADING_MARKER).exists()


@pytest.mark.parametrize("link", ["current", "current-b", "large"])
def test_delete_refuses_a_model_a_slot_points_at(dl, link, idle_docker):
    d = _model(dl, marker=REPO)
    (dl.vllm / link).symlink_to("qwen3")
    r = _delete(dl)
    assert r.status_code == 409 and "slot" in r.text, r.text
    assert (d / "config.json").exists()


def test_delete_refuses_a_model_a_running_server_serves(dl, monkeypatch):
    d = _model(dl, marker=REPO)
    _docker(monkeypatch, dl, [_Container("vllm-huihui", ["serve", "/models/qwen3", "--port"])])
    r = _delete(dl)
    assert r.status_code == 409 and "vllm-huihui" in r.text, r.text
    assert d.exists()


def test_delete_is_not_blocked_by_a_server_of_a_similar_name(dl, monkeypatch):
    _model(dl, marker=REPO)
    _docker(monkeypatch, dl, [_Container("vllm-huihui-fp8", ["serve", "/models/qwen3-fp8"])])
    assert _delete(dl).status_code == 200


def test_delete_refuses_when_docker_cannot_be_asked(dl, monkeypatch):
    d = _model(dl, marker=REPO)
    _docker(monkeypatch, dl, error=RuntimeError("unix:///var/run/docker.sock"))
    r = _delete(dl)
    assert r.status_code == 503 and "docker.sock" not in r.text, r.text
    assert d.exists()


def test_delete_refuses_without_a_docker_client(dl, monkeypatch):
    """The client is None when Docker was unreachable at the manager's start."""
    d = _model(dl, marker=REPO)
    monkeypatch.setattr(dl.models.services_api, "docker_client", None)
    assert _delete(dl).status_code == 503
    assert (d / "config.json").exists()


def test_delete_refuses_the_running_download(dl, idle_docker):
    _start(dl)
    d = dl.vllm / "qwen3"
    d.mkdir()
    (d / dl.models.DOWNLOADING_MARKER).write_text(REPO)
    r = _delete(dl)
    assert r.status_code == 409 and "cancel" in r.text, r.text
    assert d.exists()


def test_a_delete_that_fails_halfway_keeps_the_marker(dl, monkeypatch, idle_docker):
    d = _model(dl, marker=REPO)
    (d / "sub").mkdir()

    def fail(path, *a, **kw):
        raise OSError("busy")
    monkeypatch.setattr(dl.models.shutil, "rmtree", fail)
    assert _delete(dl).status_code == 500
    assert (d / dl.models.DOWNLOADING_MARKER).exists()


def test_delete_is_admin_only(main_module):
    from api import access
    assert access.requires_admin("DELETE", "/api/models/vllm/incomplete/x")


def test_a_model_being_overwritten_cannot_be_activated(dl):
    _model(dl)
    assert _post(dl, overwrite=True).status_code == 200     # listing: no marker yet
    r = dl.client.post("/api/models/vllm/activate", json={"slot": "pair-a", "model": "qwen3"})
    assert r.status_code == 409 and "being downloaded" in r.text, r.text


def test_no_download_starts_into_a_directory_being_deleted(dl, monkeypatch):
    monkeypatch.setattr(dl.models, "_deleting", {"qwen3"})
    r = _post(dl)
    assert r.status_code == 409 and "being deleted" in r.text, r.text


# ── free disk space before a download starts ─────────────────────────────────

GIB = 1 << 30


def _big_repo(monkeypatch, sizes):
    files = [hf_download.RemoteFile(f"model-{i}.safetensors", n, "ab" * 32)
             for i, n in enumerate(sizes)]
    monkeypatch.setattr(hf_download, "list_files", lambda repo_id, token, **_: files)
    return files


def _free(monkeypatch, free, seen=None):
    def disk_usage(path):
        if seen is not None:
            seen.append(path)
        return types.SimpleNamespace(total=free * 2, used=free, free=free)
    monkeypatch.setattr(hf_download.shutil, "disk_usage", disk_usage)


def test_download_starts_when_the_files_fit(dl, monkeypatch):
    _big_repo(monkeypatch, [10 * GIB])
    seen = []
    _free(monkeypatch, 13 * GIB, seen)          # 10 GiB + the 2 GiB margin fit
    r = _post(dl)
    assert r.status_code == 200, r.text
    assert r.json()["warnings"] == [] and _status(dl)["warnings"] == []
    assert len(dl.started) == 1
    # qwen3 does not exist yet: measured on its nearest existing parent
    assert seen == [dl.vllm]


def test_download_is_refused_when_the_disk_lacks_the_space(dl, monkeypatch):
    _big_repo(monkeypatch, [6 * GIB, 4 * GIB])
    _free(monkeypatch, 11 * GIB)               # 10 GiB fit, but not the margin
    r = _post(dl)
    assert r.status_code == 507, r.text
    detail = r.json()["detail"]
    assert detail["message"] == (
        "Not enough free disk space to download Qwen/Qwen3-8B: it needs 12.0 GiB "
        "(10.0 GiB of files plus a 2.0 GiB margin), and 11.0 GiB is free on the model disk")
    assert detail["code"] == "insufficient_storage"
    assert (detail["needed_bytes"], detail["margin_bytes"], detail["free_bytes"]) == (
        10 * GIB, 2 * GIB, 11 * GIB)
    assert str(dl.vllm) not in r.text
    assert dl.started == [] and _status(dl) == {}
    assert not (dl.vllm / "qwen3").exists()
    assert "refused" in dl.activity.activity_log[0]["detail"]
    # The refusal released the start: another download may begin.
    _free(monkeypatch, 100 * GIB)
    assert _post(dl).status_code == 200


def test_the_margin_grows_with_a_large_download(dl, monkeypatch):
    _big_repo(monkeypatch, [100 * GIB])
    _free(monkeypatch, 104 * GIB)              # margin is 5 GiB (5%), not 2
    r = _post(dl)
    assert r.status_code == 507 and "plus a 5.0 GiB margin" in r.text, r.text


def test_files_already_on_disk_do_not_count(dl, monkeypatch):
    """Finished files are skipped and partial files resumed: only the rest counts."""
    files = _big_repo(monkeypatch, [3000, 5000])
    d = dl.vllm / "qwen3"
    d.mkdir()
    (d / dl.models.DOWNLOADING_MARKER).write_text(REPO + "\n")
    (d / files[0].path).write_bytes(b"x" * 3000)
    (d / (files[1].path + ".incomplete")).write_bytes(b"x" * 4000)
    assert hf_download.bytes_to_fetch(files, d) == 1000
    # nothing left to fetch: no margin needed either
    (d / (files[1].path + ".incomplete")).write_bytes(b"x" * 5000)
    assert hf_download.bytes_to_fetch(files, d) == 0
    _free(monkeypatch, 0)
    assert _post(dl).status_code == 200


def test_unknown_size_does_not_block_the_download(dl, monkeypatch):
    calls = []

    def unreachable(repo_id, token, **_):
        calls.append(repo_id)
        if len(calls) == 1:
            raise httpx.ConnectError("no route")
        return _remote()
    monkeypatch.setattr(hf_download, "list_files", unreachable)
    r = _post(dl)
    assert r.status_code == 200, r.text
    assert r.json()["warnings"] == [dl.models.SPACE_UNKNOWN]
    assert _status(dl)["warnings"] == [dl.models.SPACE_UNKNOWN]
    dl.started[-1]()                            # the worker lists the repo itself
    assert _status(dl)["status"] == "done" and len(calls) == 2


def test_unreadable_free_space_does_not_block_the_download(dl, monkeypatch):
    def broken(path):
        raise PermissionError(13, "denied", str(path))
    monkeypatch.setattr(hf_download.shutil, "disk_usage", broken)
    r = _post(dl)
    assert r.status_code == 200, r.text
    assert r.json()["warnings"] == [dl.models.SPACE_UNKNOWN]


def test_worker_refuses_when_the_list_came_only_after_the_start(dl, monkeypatch):
    calls = []
    big = [hf_download.RemoteFile("model.safetensors", 50 * GIB, "ab" * 32)]

    def late(repo_id, token, **_):
        calls.append(repo_id)
        if len(calls) == 1:
            raise httpx.ConnectError("no route")
        return big
    monkeypatch.setattr(hf_download, "list_files", late)
    _free(monkeypatch, 10 * GIB)
    assert _post(dl).status_code == 200
    dl.started[-1]()
    s = _status(dl)
    assert s["status"] == "error" and "Not enough free disk space" in s["error"], s
    assert not (dl.vllm / "qwen3").exists()


def _during_the_check(monkeypatch, action):
    """Run ``action()`` while the start lists the repo for its space check."""
    answers, entered = [], []

    def listing(repo_id, token, **_):
        if not entered:     # once: a start that got through must not recurse
            entered.append(True)
            answers.append(action())
        return _remote()
    monkeypatch.setattr(hf_download, "list_files", listing)
    return answers


def test_no_second_download_or_delete_while_the_start_checks_space(dl, monkeypatch):
    _model(dl, marker=REPO)                       # an incomplete download, resumed
    answers = _during_the_check(monkeypatch, lambda: (
        _post(dl, local_name="other"), _delete(dl)))
    assert _post(dl).status_code == 200
    second, delete = answers[0]
    assert second.status_code == 409 and "already in progress" in second.text, second.text
    assert delete.status_code == 409 and "being downloaded" in delete.text, delete.text
    assert (dl.vllm / "qwen3").is_dir() and len(dl.started) == 1


def test_no_model_is_registered_under_the_name_while_the_start_checks_space(dl, monkeypatch):
    src = dl.vllm.parent / "custom" / "mine"
    src.mkdir(parents=True)
    (src / "config.json").write_text("mine")
    monkeypatch.setattr(dl.models, "MODELS_ROOT", dl.vllm.parent)
    answers = _during_the_check(monkeypatch, lambda: dl.client.post(
        "/api/models/local/register", json={"path": str(src), "name": "qwen3"}))
    assert _post(dl).status_code == 200
    assert answers[0].status_code == 409 and "being downloaded" in answers[0].text, answers[0].text
    assert not (dl.vllm / "qwen3").is_symlink()
    assert (src / "config.json").read_text() == "mine"


def test_a_name_that_became_a_link_during_the_check_is_refused(dl, monkeypatch, symlinks):
    """Whatever made the link (a register that raced the claim, a hand-made
    link): the download must not write through it into another model."""
    other = dl.vllm.parent / "custom" / "mine"
    other.mkdir(parents=True)
    (other / "config.json").write_text("mine")
    _during_the_check(monkeypatch, lambda: (dl.vllm / "qwen3").symlink_to(
        other, target_is_directory=True))
    r = _post(dl)
    assert r.status_code == 409 and "already a link" in r.text, r.text
    assert dl.started == [] and dl.models._starting is None
    assert sorted(p.name for p in other.iterdir()) == ["config.json"]
    assert (other / "config.json").read_text() == "mine"


# ── repos whose weights are only GGUF files ──────────────────────────────────

def _entries(*paths):
    return [types.SimpleNamespace(path=p, size=1, lfs=None) for p in paths]


@pytest.mark.parametrize("paths", [
    (".gitattributes", "README.md", "m-q4.gguf"),
    ("LICENSE", "config.json", "generation_config.json", "m.Q4_K_M.gguf", "m.Q8_0.gguf"),
    ("README.md", "m.imatrix", "imatrix.dat", "BF16/m-00001-of-00002.gguf"),
    ("config.json", "tokenizer.json", "tokenizer.model", "training_args.bin", "m.gguf"),
    ("adapter_config.json", "lora.gguf"),
    ("README.md", "M-Q4.GGUF", "m-q8.Gguf"),
], ids=["bare", "with-config", "split-and-imatrix", "with-tokenizer", "gguf-adapter", "capitals"])
def test_list_files_refuses_a_repo_with_only_gguf_weights(monkeypatch, paths):
    _fake_hub(monkeypatch, _entries(*paths))
    with pytest.raises(hf_download.OnlyGguf, match="GGUF"):
        hf_download.list_files("o/m", None)


@pytest.mark.parametrize("paths", [
    ("config.json", "model.safetensors", "m.gguf"),
    ("config.json", "model.safetensors", "M-Q4.GGUF"),
    ("config.json", "pytorch_model.bin", "m.gguf"),
    ("adapter_config.json", "adapter_model.safetensors"),
    ("adapter_config.json", "adapter_model.safetensors", "adapter.gguf"),
    ("tokenizer.json", "tokenizer_config.json", "vocab.txt"),
    ("model_index.json", "unet/diffusion_pytorch_model.safetensors", "vae/config.json"),
    ("flux1-dev.sft", "flux1-q4.gguf"),
    ("params.json", "consolidated.safetensors", "tekken.json"),
    ("en_US-voice.onnx", "en_US-voice.onnx.json"),
    ("README.md",),
], ids=["safetensors", "gguf-in-capitals", "bin", "lora", "lora-and-gguf", "tokenizer", "diffusion", "single-file",
        "mistral", "piper", "readme-only"])
def test_list_files_takes_every_other_repo(monkeypatch, paths):
    _fake_hub(monkeypatch, _entries(*paths))
    assert [f.path for f in hf_download.list_files("o/m", None)] == [
        p for p in paths if not p.lower().endswith(".gguf")]


def _gguf_repo(dl, monkeypatch):
    monkeypatch.setattr(hf_download, "list_files", dl.real_list_files)
    _fake_hub(monkeypatch, _entries("README.md", "config.json", "m-q4.gguf"))


def test_a_gguf_only_repo_is_refused_before_anything_is_written(dl, monkeypatch):
    _gguf_repo(dl, monkeypatch)
    r = _post(dl)
    assert r.status_code == 400, r.text
    assert r.json()["detail"]["message"] == hf_download.OnlyGguf.MESSAGE
    assert dl.started == [] and _status(dl) == {} and list(dl.vllm.iterdir()) == []
    assert "refused" in dl.activity.activity_log[0]["detail"]
    assert dl.models._starting is None            # the next download can start


def test_a_gguf_only_repo_leaves_a_finished_model_as_it_was(dl, monkeypatch):
    d = _model(dl)
    _gguf_repo(dl, monkeypatch)
    assert _post(dl, overwrite=True).status_code == 400
    assert dl.started == []
    assert sorted(p.name for p in d.iterdir()) == ["config.json", "model.safetensors"]
    assert (d / "config.json").read_text() == "mine"


@pytest.mark.parametrize("existing", [False, True])
def test_a_gguf_only_repo_found_only_after_the_start_fetches_nothing(dl, monkeypatch, existing):
    """The list could not be had before the start: the worker refuses it."""
    if existing:
        _model(dl)
    calls = []

    def late(repo_id, token, **_):
        calls.append(repo_id)
        if len(calls) == 1:
            raise httpx.ConnectError("no route")
        _gguf_repo(dl, monkeypatch)
        return dl.real_list_files(repo_id, token)
    monkeypatch.setattr(hf_download, "list_files", late)
    assert _post(dl, overwrite=existing).status_code == 200
    dl.started[-1]()
    s = _status(dl)
    assert s["status"] == "error" and s["error"] == hf_download.OnlyGguf.MESSAGE
    assert dl.server.requests == []
    if existing:
        assert [m["name"] for m in _local(dl)["models"]] == ["qwen3"]
        assert not (dl.vllm / "qwen3" / dl.models.DOWNLOADING_MARKER).exists()
    else:
        assert not (dl.vllm / "qwen3").exists()


def test_a_folder_without_weights_is_not_listed_as_ready(dl):
    """What a download of a GGUF-only repo used to leave behind."""
    left = dl.vllm / "left-behind"
    left.mkdir()
    (left / "config.json").write_text("{}")
    (left / "README.md").write_text("x")
    (dl.vllm / "empty").mkdir()
    (dl.vllm / "hand-copied").mkdir()
    (dl.vllm / "hand-copied" / "m.gguf").write_text("w")
    _model(dl, "ready")
    nested = dl.vllm / "diffusers" / "unet"
    nested.mkdir(parents=True)
    (nested / "weights.safetensors").write_text("w")

    local = _local(dl)
    assert [m["name"] for m in local["models"]] == ["diffusers", "ready"]
    assert [m["name"] for m in local["not_ready"]] == ["empty", "hand-copied", "left-behind"]
    assert all(m["reason"] == dl.models.NO_WEIGHTS for m in local["not_ready"])
    # A copy by hand may still be running: said before the advice to remove it.
    assert 0 < dl.models.NO_WEIGHTS.find("copy") < dl.models.NO_WEIGHTS.find("remove")
    assert local["incomplete"] == []


def test_a_folder_that_cannot_be_read_through_is_not_called_weightless(dl, monkeypatch):
    d = dl.vllm / "locked"
    d.mkdir()

    def denied(top, onerror=None, **kw):
        onerror(PermissionError(13, "denied"))
        return iter(())
    monkeypatch.setattr(dl.models.os, "walk", denied)
    assert dl.models._lacks_weights(d) is False


# ── what a download accepts, reports and holds on to ─────────────────────────

def test_a_pasted_repo_id_and_name_are_trimmed(dl):
    r = _post(dl, local_name=" qwen3 ", repo_id=f" {REPO}\n")
    assert r.status_code == 200, r.text
    assert (r.json()["repo_id"], r.json()["local_name"]) == (REPO, "qwen3")


def test_a_download_makes_the_model_directory_on_a_host_without_one(dl, monkeypatch, tmp_path):
    vllm = tmp_path / "new-host" / "models" / "vllm"
    monkeypatch.setattr(dl.models, "VLLM_MODEL_DIR", vllm)
    _start(dl)()
    assert _status(dl)["status"] == "done", _status(dl)
    assert (vllm / "qwen3" / "config.json").read_bytes() == CONFIG


def test_a_second_cancel_is_accepted_and_the_model_stays_held_meanwhile(dl, idle_docker):
    _model(dl)
    assert _post(dl, overwrite=True).status_code == 200
    cancel = "/api/models/vllm/download/cancel"
    assert dl.client.post(cancel).status_code == 200
    assert dl.client.post(cancel).status_code == 200
    r = dl.client.post("/api/models/vllm/activate", json={"slot": "pair-a", "model": "qwen3"})
    assert r.status_code == 409, r.text


def test_only_the_model_being_downloaded_is_held_and_only_until_it_is_done(dl):
    _model(dl, "other")
    run = _start(dl)

    def activate(model):
        return dl.client.post("/api/models/vllm/activate",
                              json={"slot": "pair-a", "model": model}).status_code

    assert activate("other") == 200
    run()
    assert activate("qwen3") == 200


def test_delete_refuses_a_model_a_server_serves_a_file_of(dl, monkeypatch):
    d = _model(dl, marker=REPO)
    _docker(monkeypatch, dl, [_Container("llm", ["--model=/models/qwen3/model.safetensors"])])
    assert _delete(dl).status_code == 409
    assert d.exists()


def test_delete_goes_ahead_when_the_slots_point_elsewhere(dl, idle_docker):
    _model(dl, "other")
    (dl.vllm / "current").symlink_to("other")
    _model(dl, marker=REPO)
    assert _delete(dl).status_code == 200


def test_delete_removes_a_link_in_the_download_but_not_what_it_points_at(dl, tmp_path,
                                                                       idle_docker):
    kept = tmp_path / "elsewhere"
    kept.mkdir()
    (kept / "file").write_text("x")
    d = _model(dl, marker=REPO)
    (d / "linked").symlink_to(kept, target_is_directory=True)
    assert _delete(dl).status_code == 200
    assert not d.exists() and (kept / "file").exists()


def test_the_marker_is_the_last_thing_a_delete_removes(dl, monkeypatch, idle_docker):
    d = _model(dl, marker=REPO)
    (d / "sub").mkdir()
    listing = dl.models.Path.iterdir

    def marker_first(path):     # the order a file system lists in is its own
        return iter(sorted(listing(path), key=lambda p: p.name != dl.models.DOWNLOADING_MARKER))

    def fail(path, *a, **kw):
        if dl.models.Path(path).samefile(d):    # all of it at once, stopping halfway
            (d / dl.models.DOWNLOADING_MARKER).unlink()
        raise OSError("busy")
    monkeypatch.setattr(dl.models.Path, "iterdir", marker_first)
    monkeypatch.setattr(dl.models.shutil, "rmtree", fail)
    assert _delete(dl).status_code == 500
    assert (d / dl.models.DOWNLOADING_MARKER).exists()


def test_the_name_is_held_while_it_is_being_deleted_and_free_after(dl, monkeypatch):
    models = dl.models
    _model(dl, marker=REPO)
    asked, answer = threading.Event(), threading.Event()

    def listing():
        asked.set()
        answer.wait(5)
        return []
    monkeypatch.setattr(models.services_api, "docker_client",
                        types.SimpleNamespace(containers=types.SimpleNamespace(list=listing)))

    async def refused(call):
        with pytest.raises(models.HTTPException) as e:
            await asyncio.wait_for(call, 5)
        return e.value.status_code

    async def drive():
        first = asyncio.ensure_future(models.delete_incomplete_download("qwen3"))
        assert await asyncio.to_thread(asked.wait, 5)
        again = asyncio.ensure_future(models.delete_incomplete_download("qwen3"))
        download = models.download_vllm_model(
            models.DownloadRequest(repo_id=REPO, local_name="qwen3"))
        statuses = [await refused(download)]
        answer.set()                    # a second delete that got through would end, too
        statuses.append(await refused(again))
        await first
        return statuses

    assert asyncio.run(drive()) == [409, 409]
    assert not (dl.vllm / "qwen3").exists()
    assert _post(dl).status_code == 200


# ── a resume after the repo changed ──────────────────────────────────────────

SHARD_1, SHARD_2 = b"1" * 200, b"2" * 200
V1 = {"config.json": CONFIG, "model-1.safetensors": SHARD_1, "sub/model-2.safetensors": SHARD_2,
      "model.safetensors.index.json": b"{}", "zz.bin": WEIGHTS}
# model-2 and the index are gone, model-1 has other content of the same size.
V2 = {"config.json": CONFIG, "model-1.safetensors": b"9" * 200, "zz.bin": WEIGHTS}


def _publish(dl, monkeypatch, files):
    dl.server.files = dict(files)
    dl.server.hook = None
    monkeypatch.setattr(hf_download, "list_files",
                        lambda repo_id, token, **_: _remote(files, lfs=("zz.bin",)))


def _cancelled_v1(dl, monkeypatch):
    """Every file of V1 finished but the last."""
    _publish(dl, monkeypatch, V1)
    run = _start(dl)
    _cancel_at(dl, "zz.bin", 512)
    run()
    assert _status(dl)["status"] == "cancelled", _status(dl)
    return dl.vllm / "qwen3"


def _files(model):
    return sorted(p.relative_to(model).as_posix() for p in model.rglob("*") if p.is_file())


def test_a_resume_does_not_mix_in_files_the_repo_has_dropped(dl, monkeypatch):
    model = _cancelled_v1(dl, monkeypatch)
    (model / "notes.txt").write_text("mine")        # not the download's: kept
    _publish(dl, monkeypatch, V2)
    _start(dl)()

    s = _status(dl)
    assert s["status"] == "done", s
    assert _files(model) == ["config.json", "model-1.safetensors", "notes.txt", "zz.bin"]
    assert (model / "model-1.safetensors").read_bytes() == V2["model-1.safetensors"]
    assert s["notes"] == ["Removed what an earlier try had downloaded and Qwen/Qwen3-8B no longer "
                          "has: model.safetensors.index.json, sub/model-2.safetensors."]
    assert s["notes"][0] in dl.activity.activity_log[0]["detail"]


def test_dropped_files_stay_until_the_new_revision_is_complete(dl, monkeypatch):
    model = _cancelled_v1(dl, monkeypatch)
    _publish(dl, monkeypatch, V2)
    run = _start(dl)
    _cancel_at(dl, "model-1.safetensors", 64)
    run()
    assert _status(dl)["status"] == "cancelled"
    assert (model / "sub" / "model-2.safetensors").read_bytes() == SHARD_2
    # Still on record for the run that does complete.
    dl.server.hook = None
    _start(dl)()
    assert _status(dl)["status"] == "done", _status(dl)
    assert not (model / "sub" / "model-2.safetensors").exists()


def test_a_dropped_file_that_cannot_be_removed_leaves_the_model_unfinished(dl, monkeypatch):
    model = _cancelled_v1(dl, monkeypatch)
    _publish(dl, monkeypatch, V2)
    real_unlink = hf_download.Path.unlink

    def unlink(path, *a, **kw):
        if path.name == "model-2.safetensors":
            raise PermissionError(13, "Permission denied", str(path))
        return real_unlink(path, *a, **kw)
    monkeypatch.setattr(hf_download.Path, "unlink", unlink)
    _start(dl)()
    assert _status(dl)["status"] == "error", _status(dl)
    assert (model / dl.models.DOWNLOADING_MARKER).exists()


def test_a_partial_file_of_a_dropped_file_is_removed_on_completion(dl, monkeypatch):
    model = _cancelled_v1(dl, monkeypatch)
    assert (model / "zz.bin.incomplete").exists()
    cache = model / ".cache" / "huggingface"
    cache.mkdir(parents=True)
    (cache / "x.incomplete").write_text("a tool's own")
    _publish(dl, monkeypatch, {"config.json": CONFIG, "model-1.safetensors": SHARD_1,
                               "model-2.safetensors": SHARD_2})
    _start(dl)()
    assert _status(dl)["status"] == "done", _status(dl)
    assert _files(model) == [".cache/huggingface/x.incomplete", "config.json",
                             "model-1.safetensors", "model-2.safetensors"]


def test_files_the_repo_does_not_list_are_kept_and_named(dl):
    model = _model(dl)                     # a finished model, updated over
    for name in ("old-shard.safetensors", "old.safetensors.index.json", "README.old"):
        (model / name).write_text("old")
    _start(dl, overwrite=True)()
    s = _status(dl)
    assert s["status"] == "done", s
    assert (model / "old-shard.safetensors").read_text() == "old"
    assert s["notes"] == ["The folder also holds weight or index files that Qwen/Qwen3-8B does not "
                          "list, left as they are: old-shard.safetensors, old.safetensors.index.json. "
                          "Check them before you load the model."]


def test_a_cancel_into_an_empty_folder_that_was_there_leaves_it(dl):
    d = dl.vllm / "qwen3"
    d.mkdir()
    run = _start(dl)
    assert dl.client.post("/api/models/vllm/download/cancel").status_code == 200
    run()
    s = _status(dl)
    assert s["status"] == "cancelled" and s["unfinished"] is False, s
    assert d.is_dir() and list(d.iterdir()) == []


def test_a_long_list_of_unlisted_files_is_cut_short(dl):
    notes = dl.models._folder_notes("o/m", [], [f"{i}.bin" for i in range(7)])
    assert "0.bin, 1.bin, 2.bin, 3.bin, 4.bin and 2 more." in notes[0]


def test_a_record_left_in_a_finished_model_removes_nothing(dl, monkeypatch):
    """One that an older manager finished, say: it knows the marker only."""
    model = _model(dl)
    (model / "old.safetensors").write_text("old")
    (model / hf_download.RECORD_NAME).write_text('"old.safetensors"\n')
    _start(dl, overwrite=True)()
    assert _status(dl)["status"] == "done", _status(dl)
    assert (model / "old.safetensors").read_text() == "old"
    assert not (model / hf_download.RECORD_NAME).exists()


def test_only_records_of_files_inside_the_folder_are_removed(tmp_path, symlinks):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "kept").write_text("x")
    dest = tmp_path / "model"
    (dest / "dir").mkdir(parents=True)
    (dest / "link").symlink_to(outside, target_is_directory=True)
    (dest / "gone.txt").write_text("x")
    (dest / hf_download.RECORD_NAME).write_text(
        '"link/kept"\n"../outside/kept"\n"dir"\n"never-there"\n7\n"cut off\n"gone.txt"\n')
    removed, unlisted = hf_download.tidy(dest, [])
    assert removed == ["gone.txt"] and unlisted == []
    assert (outside / "kept").exists() and (dest / "dir").is_dir()


def test_a_marker_and_record_alone_take_any_repo(dl):
    d = dl.vllm / "qwen3"
    d.mkdir()
    (d / dl.models.DOWNLOADING_MARKER).write_text("org/other\n")
    (d / hf_download.RECORD_NAME).write_text('"a.safetensors"\n')
    assert _post(dl).status_code == 200


# ── a resume when the repo has nothing whole to put in place ─────────────────

NEW_CONFIG = b'{"architectures": ["Y"]}'


def _index(*shards):
    return json.dumps({"weight_map": {f"w{i}": s for i, s in enumerate(shards)}}).encode()


def _snapshot(model):
    return {name: (model / name).read_bytes() for name in _files(model)}


def _refused(dl, monkeypatch, files):
    """Cancel V1, publish ``files``, resume: it must end in an error with the
    folder as it was. Returns the error."""
    model = _cancelled_v1(dl, monkeypatch)
    before = _snapshot(model)
    _publish(dl, monkeypatch, files)
    _start(dl)()
    s = _status(dl)
    assert s["status"] == "error", s
    assert _snapshot(model) == before       # marker, record, config.json and all
    assert _local(dl)["incomplete"] == ["qwen3"]
    assert "What was downloaded is kept" in s["error"], s
    assert "free the space" in s["error"]
    assert s["error"] in dl.activity.activity_log[0]["detail"]
    return s["error"]


def test_a_repo_without_weights_any_more_removes_nothing(dl, monkeypatch):
    error = _refused(dl, monkeypatch, {"config.json": NEW_CONFIG, "README.md": b"gone"})
    assert error.startswith("Qwen/Qwen3-8B has no weight files any more")
    assert "Resume" not in error


def test_a_repo_without_weights_keeps_a_lone_partial_one(dl, monkeypatch):
    _publish(dl, monkeypatch, {"config.json": CONFIG, "model.safetensors": WEIGHTS})
    run = _start(dl)
    _cancel_at(dl, "model.safetensors", 256)
    run()
    _publish(dl, monkeypatch, {"config.json": NEW_CONFIG})
    _start(dl)()
    assert _status(dl)["status"] == "error", _status(dl)
    model = dl.vllm / "qwen3"
    assert (model / "model.safetensors.incomplete").stat().st_size == 256
    assert (model / "config.json").read_bytes() == CONFIG


@pytest.mark.parametrize("files", [
    {"model.safetensors.index.json": _index("new-1.safetensors", "new-2.safetensors"),
     "new-1.safetensors": SHARD_1},
    {"unet/x.safetensors.index.json": _index("a.safetensors"), "a.safetensors": SHARD_1},
    {"model.safetensors.index.json": b"not json", "new-1.safetensors": SHARD_1},
    {"model.safetensors.index.json": b"[]", "new-1.safetensors": SHARD_1},
    {"pytorch_model.bin.index.json": _index("new-1.bin", "new-2.bin"), "new-1.bin": SHARD_1},
], ids=["shard missing", "shard beside another folder's index", "not json", "no weight map",
        "bin shard missing"])
def test_an_upload_under_way_removes_nothing(dl, monkeypatch, files):
    error = _refused(dl, monkeypatch, {"config.json": NEW_CONFIG, **files})
    assert "index.json in Qwen/Qwen3-8B names weight files" in error
    assert "Try Resume again later" in error


@pytest.mark.parametrize("files", [
    {"extra/args.pt": b"x"}, {"new-1.safetensors": SHARD_1[:100]}], ids=["a small file", "a first shard, no index"])
def test_far_smaller_weights_do_not_replace_what_is_there(dl, monkeypatch, files):
    error = _refused(dl, monkeypatch, {"config.json": NEW_CONFIG, **files})
    assert "less than half the size" in error and "Try Resume again later, or delete" in error


def test_far_smaller_weights_do_not_replace_a_lone_partial_one(dl, monkeypatch):
    _publish(dl, monkeypatch, {"config.json": CONFIG, "model.safetensors": WEIGHTS})
    run = _start(dl)
    _cancel_at(dl, "model.safetensors", 256)
    run()
    _publish(dl, monkeypatch, {"config.json": CONFIG, "new.safetensors": WEIGHTS[:100]})
    _start(dl)()
    assert "less than half the size" in (_status(dl).get("error") or ""), _status(dl)
    assert (dl.vllm / "qwen3" / "model.safetensors.incomplete").stat().st_size == 256


def test_far_smaller_weights_do_not_replace_a_finished_one(dl, monkeypatch):
    model = _cancelled_v1(dl, monkeypatch)
    for partial in model.glob("*.incomplete"):
        partial.unlink()
    finished = _snapshot(model)
    assert any(name.endswith(".safetensors") for name in finished), finished
    _publish(dl, monkeypatch, {"config.json": CONFIG, "new.safetensors": b"xy"})
    _start(dl)()
    assert "less than half the size" in (_status(dl).get("error") or ""), _status(dl)
    assert _snapshot(model) == finished


def test_a_far_smaller_model_replacing_a_finished_one_can_be_resumed(dl, monkeypatch):
    """The old weights are not on record: no download would remove them."""
    model = _model(dl)
    (model / "old.safetensors").write_bytes(b"o" * 10 * len(WEIGHTS))
    run = _start(dl, overwrite=True)
    _cancel_at(dl, "model.safetensors", 256)
    run()
    assert _status(dl)["status"] == "cancelled", _status(dl)
    _publish(dl, monkeypatch, {"config.json": CONFIG, "model.safetensors": WEIGHTS})
    _start(dl)()
    assert _status(dl)["status"] == "done", _status(dl)
    assert (model / "old.safetensors").stat().st_size == 10 * len(WEIGHTS)


def test_an_index_is_read_up_to_a_limit(dl, monkeypatch):
    monkeypatch.setattr(hf_download, "INDEX_MAX", 1000)
    index = _index("new-1.safetensors")
    assert _resume_with_index(dl, monkeypatch, index.ljust(1000)) is None
    error = _resume_with_index(dl, monkeypatch, index.ljust(1001))
    assert "model.safetensors.index.json is too large" in error


def _resume_with_index(dl, monkeypatch, index):
    shutil.rmtree(dl.vllm / "qwen3", ignore_errors=True)
    _cancelled_v1(dl, monkeypatch)
    _publish(dl, monkeypatch, {"config.json": CONFIG, "new-1.safetensors": WEIGHTS,
                               "model.safetensors.index.json": index})
    _start(dl)()
    return _status(dl).get("error")


def test_reading_an_index_stops_when_cancelled():
    cancel, sent = threading.Event(), []

    def body():
        for _ in range(50):
            sent.append(1)
            cancel.set()
            yield b" " * hf_download.CHUNK_SIZE
    with _http(lambda request: httpx.Response(200, content=body())) as http, \
            pytest.raises(hf_download.Cancelled):
        hf_download._fetch_bytes(http, "o/m", "x.safetensors.index.json", cancel)
    assert len(sent) < 5


def test_a_resume_goes_on_once_the_upload_is_whole(dl, monkeypatch):
    index = _index("new-1.safetensors", "new-2.safetensors")
    part = {"config.json": CONFIG, "model.safetensors.index.json": index,
            "new-1.safetensors": SHARD_1}
    _refused(dl, monkeypatch, part)
    _publish(dl, monkeypatch, part | {"new-2.safetensors": SHARD_2,
                                      "unet/x.safetensors.index.json": _index("a.safetensors"),
                                      "unet/a.safetensors": SHARD_2,
                                      # left behind for .bin files that are gone
                                      "pytorch_model.bin.index.json": _index("gone.bin")})
    _start(dl)()
    assert _status(dl)["status"] == "done", _status(dl)
    assert not (dl.vllm / "qwen3" / "model-1.safetensors").exists()


def test_an_index_that_cannot_be_fetched_removes_nothing(dl, monkeypatch):
    model = _cancelled_v1(dl, monkeypatch)
    before = _snapshot(model)
    _publish(dl, monkeypatch, {"config.json": NEW_CONFIG, "new-1.safetensors": SHARD_1,
                               "model.safetensors.index.json": _index("new-1.safetensors")})
    del dl.server.files["model.safetensors.index.json"]         # listed, but HTTP 404
    _start(dl)()
    s = _status(dl)
    assert s["status"] == "error" and "HTTP 404" in s["error"], s
    assert _snapshot(model) == before


def test_an_index_request_that_fails_does_not_quote_its_address():
    def broken(request):
        raise httpx.ConnectError("https://cdn.example/x?sig=placeholder")
    with _http(broken) as http, pytest.raises(hf_download.DownloadError) as caught:
        hf_download._fetch_bytes(http, "o/m", "model.safetensors.index.json", threading.Event())
    assert "cdn.example" not in str(caught.value)


def test_a_record_line_cut_short_does_not_swallow_the_next(tmp_path):
    (tmp_path / hf_download.RECORD_NAME).write_bytes(b'"a.safetensors"\n"cut')
    hf_download._record(tmp_path, "b.safetensors")
    hf_download._record(tmp_path, "c.safetensors")
    assert hf_download._recorded(tmp_path) == {"a.safetensors", "b.safetensors", "c.safetensors"}


@pytest.mark.parametrize("listed,recorded", [("real", "link"), ("link", "real")])
def test_a_listed_file_is_not_removed_under_its_other_name(tmp_path, symlinks, listed, recorded):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to("real", target_is_directory=True)
    (tmp_path / "real" / "w.safetensors").write_text("x")
    hf_download._record(tmp_path, f"{recorded}/w.safetensors")
    removed, unlisted = hf_download.tidy(
        tmp_path, [hf_download.RemoteFile(f"{listed}/w.safetensors", 1)])
    assert removed == [] and unlisted == []
    assert (tmp_path / "real" / "w.safetensors").exists()


@pytest.mark.parametrize("ending", ["cancelled", "error"])
def test_deleting_the_unfinished_model_drops_what_the_status_says_of_it(dl, monkeypatch,
                                                                       idle_docker, ending):
    if ending == "cancelled":
        _cancelled_v1(dl, monkeypatch)
    else:
        _refused(dl, monkeypatch, {"config.json": NEW_CONFIG})
    _model(dl, "other", marker=REPO)
    assert _delete(dl, "other").status_code == 200
    assert _status(dl)["status"] == ending          # another folder's: stays
    assert _delete(dl).status_code == 200
    assert _status(dl) == {}


def test_a_record_line_nested_too_deeply_is_skipped(tmp_path):
    (tmp_path / hf_download.RECORD_NAME).write_text("[" * 100_000 + '\n"a.safetensors"\n')
    assert hf_download._recorded(tmp_path) == {"a.safetensors"}


# ── a Hub that stalls, trickles or refuses the file list ────────────────────
# A stand-in Hub on a real socket (127.0.0.1) where the network matters: a
# read that blocks, a client timeout. Nothing reaches the real Hub.

class StandIn:
    """Serves the tree listing and files of any repo. ``tree``: "hang" never
    answers the listing. A file's body is sent up to ``stall_after`` bytes, then
    nothing (0: not even the headers); or up to ``cut_after`` bytes, then the
    connection is closed; or ``trickle`` bytes at a time every 50 ms."""

    def __init__(self, files=FILES, tree=None, stall_after=None, trickle=None,
                 cut_after=None):
        import http.server
        self.files, self.tree = dict(files), tree
        self.stall_after, self.trickle = stall_after, trickle
        self.cut_after = cut_after
        self.release = threading.Event()
        self.paths = []
        stand_in = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                stand_in.paths.append(self.path)
                if "/tree/" in self.path:
                    if stand_in.tree == "hang":
                        stand_in.release.wait(30)
                        return
                    self._send(json.dumps(_tree_json(_entries_of(stand_in.files))).encode())
                    return
                data = stand_in.files[self.path.split("/resolve/main/", 1)[1]]
                if stand_in.stall_after == 0:           # not even the headers
                    stand_in.release.wait(30)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if stand_in.cut_after is not None:
                    self.wfile.write(data[:stand_in.cut_after])
                    self.wfile.flush()
                    self.close_connection = True
                    return
                if stand_in.stall_after is not None:
                    self.wfile.write(data[:stand_in.stall_after])
                    self.wfile.flush()
                    stand_in.release.wait(30)
                    return
                step = stand_in.trickle or len(data)
                for i in range(0, len(data), step):
                    if stand_in.release.is_set():
                        return
                    self.wfile.write(data[i:i + step])
                    self.wfile.flush()
                    if stand_in.trickle:
                        stand_in.release.wait(0.05)

            def _send(self, body):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


def _entries_of(files):
    return [types.SimpleNamespace(path=p, size=len(b), lfs={"sha256": _sha(b)},
                                  blob_id=_blob_id(b)) for p, b in files.items()]


@pytest.fixture
def stand_in(monkeypatch):
    made = []

    def make(**kw):
        hub = StandIn(**kw)
        made.append(hub)
        monkeypatch.setenv("HF_ENDPOINT", hub.url)
        if kw.get("tree"):
            # The listing's own client, on the socket: not a mock transport.
            monkeypatch.setattr(hf_download, "_list_client", lambda token: (
                hf_download._new_client(token, httpx.Timeout(10.0), None)))
        return hub
    yield make
    for hub in made:
        hub.close()


def _in_thread(target):
    box = {}

    def run():
        try:
            box["result"] = target()
        except BaseException as e:      # handed to the test
            box["error"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.box = box
    return t


def _ends_within(t, seconds):
    t.join(seconds)
    assert not t.is_alive(), f"still running after {seconds} s"
    return t.box


def _wait_for(check, seconds=5):
    import time
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


# F1: a listing that never answers

def test_a_listing_that_never_answers_ends_at_its_time_limit(stand_in):
    import time
    stand_in(tree="hang")
    started = time.monotonic()
    box = _ends_within(_in_thread(lambda: hf_download.list_files(REPO, None, timeout=0.5)), 5)
    assert isinstance(box.get("error"), hf_download.HubUnreachable), box
    assert str(box["error"]) == f"Hugging Face did not send the file list of {REPO} within 0.5 s"
    assert time.monotonic() - started < 2


def test_a_cancel_ends_a_listing_that_never_answers_at_once(stand_in):
    hub = stand_in(tree="hang")
    cancel = threading.Event()
    t = _in_thread(lambda: hf_download.list_files(REPO, None, cancel=cancel, timeout=60))
    _wait_for(lambda: hub.paths)
    cancel.set()
    assert isinstance(_ends_within(t, 2).get("error"), hf_download.Cancelled)


def _hung_hub_download(dl, monkeypatch, stand_in):
    """A download whose start found no answer: the worker lists a Hub that never answers."""
    hub = stand_in(tree="hang")
    monkeypatch.setattr(hf_download, "list_files", dl.real_list_files)
    monkeypatch.setattr(dl.models, "LIST_TIMEOUT", 0.5)
    r = _post(dl)
    assert r.status_code == 200, r.text
    assert r.json()["warnings"] == [dl.models.SPACE_UNKNOWN]
    return hub


def test_a_hub_that_never_lists_ends_the_download_at_the_time_limit(dl, monkeypatch, stand_in):
    _hung_hub_download(dl, monkeypatch, stand_in)
    monkeypatch.setattr(dl.models, "WORKER_LIST_TIMEOUT", 0.5)
    _ends_within(_in_thread(dl.started[-1]), 5)
    s = _status(dl)
    assert s["status"] == "error" and "did not send the file list" in s["error"], s
    assert not (dl.vllm / "qwen3").exists()
    assert _post(dl, local_name="other").status_code == 200     # nothing is held


def test_a_cancel_ends_the_worker_s_listing_at_once(dl, monkeypatch, stand_in):
    hub = _hung_hub_download(dl, monkeypatch, stand_in)
    asked = len(hub.paths)
    worker = _in_thread(dl.started[-1])
    _wait_for(lambda: len(hub.paths) > asked)          # the worker is listing
    assert _status(dl)["phase"] == "listing"
    assert dl.client.post("/api/models/vllm/download/cancel").status_code == 200
    _ends_within(worker, 2)
    s = _status(dl)
    assert s["status"] == "cancelled" and s["unfinished"] is False, s
    assert not (dl.vllm / "qwen3").exists()
    # Neither another download nor a delete is held up.
    monkeypatch.setattr(hf_download, "list_files", lambda repo_id, token, **_: _remote())
    assert _post(dl, local_name="other").status_code == 200


# F2: a cancel while a transfer is stalled

def test_a_cancel_ends_a_transfer_stalled_mid_file_at_once(tmp_path, stand_in):
    stand_in(stall_after=300)
    cancel, seen = threading.Event(), []
    before = set(threading.enumerate())
    with hf_download.client(None) as http:
        t = _in_thread(lambda: hf_download.fetch_file(http, REPO, _remote()[1], tmp_path,
                                                      cancel, seen.append))
        _wait_for(lambda: seen and seen[-1] == 300)
        cancel.set()
        assert isinstance(_ends_within(t, 2).get("error"), hf_download.Cancelled)
        # The request's own thread is not left blocked on the socket either: the
        # socket is shut down. (Windows does not end a blocked read that way;
        # the manager runs on Linux.)
        if sys.platform != "win32":
            _wait_for(lambda: not [x for x in threading.enumerate()
                                   if x.name == "hf-request" and x not in before], 2)
    assert (tmp_path / "model.safetensors.incomplete").read_bytes() == WEIGHTS[:300]
    assert not (tmp_path / "model.safetensors").exists()


def test_a_cancel_ends_a_request_whose_headers_never_come(tmp_path):
    cancel, stalled, release = threading.Event(), threading.Event(), threading.Event()

    def answer(request):
        stalled.set()
        release.wait(30)
        return httpx.Response(500)
    try:
        with _http(answer) as http:
            t = _in_thread(lambda: hf_download.fetch_file(http, REPO, _remote()[1], tmp_path,
                                                          cancel, lambda n: None))
            assert stalled.wait(5)
            cancel.set()
            assert isinstance(_ends_within(t, 2).get("error"), hf_download.Cancelled)
    finally:
        release.set()


def test_a_cancel_ends_a_socket_request_before_its_headers(tmp_path, stand_in):
    hub = stand_in(stall_after=0)
    cancel = threading.Event()
    with hf_download.client(None) as http:
        t = _in_thread(lambda: hf_download.fetch_file(http, REPO, _remote()[1], tmp_path,
                                                      cancel, lambda n: None))
        _wait_for(lambda: hub.paths)
        cancel.set()
        assert isinstance(_ends_within(t, 2).get("error"), hf_download.Cancelled)

def test_a_cancelled_stalled_download_ends_cancelled_with_what_is_kept(dl):
    stalled, release = threading.Event(), threading.Event()

    def stall(path, i):
        if path == "model.safetensors" and i == 256:
            stalled.set()
            release.wait(30)
    dl.server.hook = stall
    worker = _in_thread(_start(dl))
    try:
        assert stalled.wait(5)
        assert dl.client.post("/api/models/vllm/download/cancel").status_code == 200
        _ends_within(worker, 2)
    finally:
        release.set()
    s = _status(dl)
    assert s["status"] == "cancelled" and s["unfinished"] is True, s
    assert s["kept_bytes"] == len(CONFIG) + 256
    assert (dl.vllm / "qwen3" / "model.safetensors.incomplete").read_bytes() == WEIGHTS[:256]


def test_an_error_that_follows_a_cancel_reports_cancelled(dl, monkeypatch):
    def fetch(http, repo_id, rf, dest, cancel, on_progress):
        (dest / (rf.path + ".incomplete")).write_bytes(b"x" * 10)
        dl.client.post("/api/models/vllm/download/cancel")
        raise hf_download.DownloadError("Network error talking to Hugging Face (ReadTimeout)")
    monkeypatch.setattr(hf_download, "fetch_file", fetch)
    _start(dl)()
    s = _status(dl)
    assert s["status"] == "cancelled" and "error" not in s, s
    assert s["unfinished"] is True and s["kept_bytes"] == 10, s
    assert "cancelled" in dl.activity.activity_log[0]["detail"]


def test_a_network_error_after_a_cancel_is_a_cancel(tmp_path):
    cancel = threading.Event()

    def cut(request):
        def body():
            yield WEIGHTS[:64]
            cancel.set()
            raise httpx.ReadError("cut")
        return httpx.Response(200, content=body())
    with _http(cut) as http, pytest.raises(hf_download.Cancelled):
        hf_download.fetch_file(http, REPO, _remote()[1], tmp_path, cancel, lambda n: None)


# F7: a refused or failed listing is a refusal, before the start

@pytest.fixture
def no_retry_wait(monkeypatch):
    monkeypatch.setattr(hf_download, "LIST_RETRY_DELAYS", (0.0, 0.0, 0.0, 0.0))


@pytest.mark.parametrize("code,status,says,tries", [
    (401, 404, "refused access (HTTP 401)", 1),
    (403, 404, "refused access (HTTP 403)", 1),
    (404, 404, f"Hugging Face has no repo {REPO} (HTTP 404); check the name", 1),
    (429, 503, "too many requests (HTTP 429); wait a few minutes", 5),
    (500, 502, f"could not list the files of {REPO} (HTTP 500); try again later", 5),
])
def test_a_refused_listing_refuses_the_start(dl, monkeypatch, no_retry_wait,
                                             code, status, says, tries):
    asked = []
    monkeypatch.setattr(hf_download, "list_files", dl.real_list_files)
    _list_hub(monkeypatch, lambda request: asked.append(request) or httpx.Response(code))
    r = _post(dl)
    assert r.status_code == status, r.text
    assert says in r.json()["detail"]["message"]
    assert "could not be determined" not in r.text
    assert dl.started == [] and _status(dl) == {} and list(dl.vllm.iterdir()) == []
    # 429 and 5xx are asked again a few times; nothing else, and no second listing.
    assert len(asked) == tries
    assert "refused" in dl.activity.activity_log[0]["detail"]
    assert dl.models._starting is None


def _fails_then_lists(answers):
    """A tree listing that answers ``answers`` in turn (a status, or an
    exception to raise), then the repo's files."""
    asked = []

    def tree(request):
        asked.append(request)
        if len(asked) <= len(answers):
            answer = answers[len(asked) - 1]
            if isinstance(answer, Exception):
                raise answer
            return answer
        return httpx.Response(200, json=_tree_json(_entries_of(FILES)))
    return tree, asked


@pytest.mark.parametrize("answer", [
    httpx.Response(502), httpx.Response(429), httpx.Response(503),
    httpx.RemoteProtocolError("dropped"), httpx.ConnectError("no route"),
], ids=["502", "429", "503", "dropped", "no-connection"])
def test_one_failed_listing_is_asked_again_and_the_download_starts(dl, monkeypatch,
                                                                   no_retry_wait, answer):
    tree, asked = _fails_then_lists([answer])
    monkeypatch.setattr(hf_download, "list_files", dl.real_list_files)
    _list_hub(monkeypatch, tree)
    r = _post(dl)
    assert r.status_code == 200, r.text
    assert r.json()["warnings"] == [] and len(asked) == 2
    dl.started[-1]()
    assert _status(dl)["status"] == "done", _status(dl)


def test_retry_after_is_honoured_within_the_time_limit(monkeypatch):
    import time
    tree, asked = _fails_then_lists([httpx.Response(429, headers={"Retry-After": "1"})])
    _list_hub(monkeypatch, tree)
    started = time.monotonic()
    assert len(hf_download.list_files(REPO, None)) == len(FILES)
    assert len(asked) == 2 and time.monotonic() - started >= 0.9


@pytest.mark.parametrize("value", ["\u00b2".encode(), b"Fri, 31 Dec 99999 23:59:59 GMT",
                                   b"Mon, 01 Jan 0001 00:00:00 +9999", b"soon", b""])
def test_a_broken_retry_after_counts_as_none(monkeypatch, no_retry_wait, value):
    tree, asked = _fails_then_lists([httpx.Response(503, headers=[(b"Retry-After", value)])])
    _list_hub(monkeypatch, tree)
    assert len(hf_download.list_files(REPO, None)) == len(FILES)
    assert len(asked) == 2


def test_a_retry_after_beyond_the_time_limit_is_not_waited_for(monkeypatch):
    import time
    tree, asked = _fails_then_lists([httpx.Response(429, headers={"Retry-After": "120"})])
    _list_hub(monkeypatch, tree)
    started = time.monotonic()
    with pytest.raises(hf_download.ListingFailed) as e:
        hf_download.list_files(REPO, None, timeout=30)
    assert e.value.status_code == 429 and len(asked) == 1
    assert time.monotonic() - started < 2


def test_a_cancel_ends_the_wait_between_tries(monkeypatch):
    tree, asked = _fails_then_lists([httpx.Response(500, headers={"Retry-After": "30"})])
    _list_hub(monkeypatch, tree)
    cancel = threading.Event()
    t = _in_thread(lambda: hf_download.list_files(REPO, None, cancel=cancel, timeout=60))
    _wait_for(lambda: asked)
    cancel.set()
    assert isinstance(_ends_within(t, 2).get("error"), hf_download.Cancelled)
    assert len(asked) == 1


def test_a_dropped_connection_in_the_worker_s_listing_is_asked_again(dl, monkeypatch,
                                                                    no_retry_wait):
    tree, asked = _fails_then_lists([httpx.RemoteProtocolError("dropped")])
    calls = []

    def listing(repo_id, token, **kw):
        calls.append(kw)
        if len(calls) == 1:                 # the start: no answer in time
            raise hf_download.HubUnreachable("no answer")
        return dl.real_list_files(repo_id, token, **kw)
    monkeypatch.setattr(hf_download, "list_files", listing)
    _list_hub(monkeypatch, tree)
    assert _post(dl).status_code == 200
    dl.started[-1]()
    assert _status(dl)["status"] == "done", _status(dl)
    assert len(asked) == 2


def test_an_unreadable_listing_refuses_the_start(dl, monkeypatch):
    monkeypatch.setattr(hf_download, "list_files", dl.real_list_files)
    _list_hub(monkeypatch, lambda request: httpx.Response(200, content=b"<html>"))
    r = _post(dl)
    assert r.status_code == 502 and "could not be read" in r.text, r.text
    assert dl.started == []


def test_a_listing_that_cannot_reach_the_hub_still_starts_unchecked(dl, monkeypatch,
                                                                   no_retry_wait):
    asked = []

    def unreachable(request):
        asked.append(request)
        raise httpx.ConnectError("no route")
    monkeypatch.setattr(hf_download, "list_files", dl.real_list_files)
    _list_hub(monkeypatch, unreachable)
    r = _post(dl)
    assert r.status_code == 200, r.text
    assert r.json()["warnings"] == [dl.models.SPACE_UNKNOWN]
    assert len(asked) == 5


def test_the_listing_follows_the_hub_s_pages_on_its_origin_only(monkeypatch):
    asked = []

    def pages(request):
        asked.append(str(request.url))
        if "cursor" not in str(request.url):
            return httpx.Response(200, json=_tree_json(_entries("a.json")), headers={
                "Link": '<https://hub.invalid/api/models/o/m/tree/main?cursor=2>; rel="next"'})
        return httpx.Response(200, json=_tree_json(_entries("b.json")))
    monkeypatch.setenv("HF_ENDPOINT", "https://hub.invalid")
    _list_hub(monkeypatch, pages)
    assert [f.path for f in hf_download.list_files("o/m", None)] == ["a.json", "b.json"]
    assert len(asked) == 2

    hosts = []

    def elsewhere(request):
        hosts.append(request.url.host)
        if request.url.host == "hub.invalid":
            return httpx.Response(200, json=_tree_json(_entries("a.json")), headers={
                "Link": '<https://other.invalid/api/models/o/m/tree/main?cursor=2>; rel="next"'})
        return httpx.Response(200, json=_tree_json(_entries("b.json")))
    _list_hub(monkeypatch, elsewhere)
    with pytest.raises(hf_download.ListingFailed):
        hf_download.list_files("o/m", None)
    assert hosts == ["hub.invalid"]


@pytest.mark.parametrize("endpoint,link", [
    ("https://hub.invalid", "https://HUB.invalid:443/api/models/o/m/tree/main?cursor=2"),
    ("https://Hub.invalid:443", "https://hub.invalid/api/models/o/m/tree/main?cursor=2"),
    ("http://hub.invalid:80", "/api/models/o/m/tree/main?cursor=2"),
])
def test_the_same_origin_written_another_way_is_followed(monkeypatch, endpoint, link):
    def pages(request):
        if "cursor" not in str(request.url):
            return httpx.Response(200, json=_tree_json(_entries("a.json")),
                                  headers={"Link": f'<{link}>; rel="next"'})
        return httpx.Response(200, json=_tree_json(_entries("b.json")))
    monkeypatch.setenv("HF_ENDPOINT", endpoint)
    _list_hub(monkeypatch, pages)
    assert [f.path for f in hf_download.list_files("o/m", None)] == ["a.json", "b.json"]


@pytest.mark.parametrize("other", ["http://hub.invalid/x", "https://hub.invalid:8443/x"])
def test_another_scheme_or_port_is_not_followed(monkeypatch, other):
    hosts = []

    def pages(request):
        hosts.append(str(request.url))
        return httpx.Response(200, json=[], headers={"Link": f'<{other}>; rel="next"'})
    monkeypatch.setenv("HF_ENDPOINT", "https://hub.invalid")
    _list_hub(monkeypatch, pages)
    with pytest.raises(hf_download.ListingFailed):
        hf_download.list_files("o/m", None)
    assert len(hosts) == 1


def test_a_listing_of_endless_pages_is_cut_off(monkeypatch):
    asked = []

    def again(request):
        asked.append(request)
        return httpx.Response(200, json=[], headers={"Link": f'<{request.url}>; rel="next"'})
    monkeypatch.setattr(hf_download, "LIST_MAX_PAGES", 3)
    _list_hub(monkeypatch, again)
    with pytest.raises(hf_download.ListingFailed):
        hf_download.list_files("o/m", None)
    assert len(asked) == 3


def test_a_page_too_large_is_refused(monkeypatch):
    _fake_hub(monkeypatch, _entries(*[f"f{i}.json" for i in range(50)]))
    monkeypatch.setattr(hf_download, "LIST_PAGE_MAX", 1000)
    with pytest.raises(hf_download.ListingFailed, match="could not be read"):
        hf_download.list_files("o/m", None)


def test_each_step_of_a_listing_request_has_a_time_limit():
    with hf_download._list_client(None) as http:
        assert http.timeout == httpx.Timeout(hf_download.LIST_REQUEST_TIMEOUT)
    assert hf_download.LIST_REQUEST_TIMEOUT == 30.0


def test_a_folder_entry_is_not_taken_for_a_file(monkeypatch):
    tree = [{"type": "directory", "path": "sub", "size": 0, "oid": "1" * 40},
            {"type": "file", "path": "sub/a.json", "size": 2, "oid": "2" * 40}]
    _list_hub(monkeypatch, lambda request: httpx.Response(200, json=tree))
    assert [f.path for f in hf_download.list_files("o/m", None)] == ["sub/a.json"]


def test_a_listing_request_is_logged_without_its_query(monkeypatch, caplog):
    import logging
    _fake_hub(monkeypatch, _entries("a.json"))
    with caplog.at_level(logging.INFO, logger="httpx"):
        hf_download.list_files("o/m", None)
    lines = [x.getMessage() for x in caplog.records if x.name == "httpx"]
    assert len(lines) == 1 and "/tree/main?***" in lines[0], lines
    assert "recursive" not in caplog.text


# F8: progress and cancel on a slow link

def test_progress_is_reported_as_the_bytes_arrive(tmp_path):
    """Not once per MiB: the server's 64-byte pieces each count."""
    seen = []
    with _http(Server(chunk=64)) as http:
        hf_download.fetch_file(http, REPO, _remote()[1], tmp_path, _Never(), seen.append)
    assert seen == list(range(0, len(WEIGHTS) + 1, 64))


def test_a_cancel_on_a_trickle_ends_within_a_second(tmp_path, stand_in):
    import time
    big = {"model.safetensors": bytes(range(256)) * 8192}          # 2 MiB
    stand_in(files=big, trickle=512)                                # about 10 KB/s
    rf = _remote(big)[0]
    cancel, seen = threading.Event(), []
    with hf_download.client(None) as http:
        t = _in_thread(lambda: hf_download.fetch_file(http, REPO, rf, tmp_path, cancel,
                                                      seen.append))
        _wait_for(lambda: seen and seen[-1] > 0, 2)                # progress before a MiB
        cancel.set()
        started = time.monotonic()
        assert isinstance(_ends_within(t, 2).get("error"), hf_download.Cancelled)
        assert time.monotonic() - started < 1


def _readable_always(monkeypatch):
    """As on a real TLS link, where the start of the next record is on the
    socket before the rest of it: the socket always looks readable. Returns
    the ``whole_record`` of each call."""
    asked = []

    def readable(sock, whole_record=False):
        asked.append(whole_record)
        return True
    monkeypatch.setattr(hf_download, "_readable", readable)
    return asked


def test_a_socket_that_always_looks_readable_still_shows_progress(tmp_path, stand_in,
                                                                   monkeypatch):
    big = {"model.safetensors": bytes(range(256)) * 256}           # 64 KiB at about 10 KB/s
    stand_in(files=big, trickle=512)
    asked = _readable_always(monkeypatch)
    rf = _remote(big)[0]
    cancel, seen = threading.Event(), []
    with hf_download.client(None) as http:
        t = _in_thread(lambda: hf_download.fetch_file(http, REPO, rf, tmp_path, cancel,
                                                      seen.append))
        _wait_for(lambda: len(seen) >= 4, 3)          # not one piece for the whole file
        cancel.set()
        assert isinstance(_ends_within(t, 2).get("error"), hf_download.Cancelled)
    kept = (tmp_path / "model.safetensors.incomplete").stat().st_size
    assert 0 < kept < len(big["model.safetensors"]) and kept == seen[-1]
    assert True in asked            # a slow link: only whole TLS records count


@pytest.mark.parametrize("readable", ["real", "always"])
def test_a_cut_right_after_the_data_keeps_what_came(tmp_path, stand_in, monkeypatch, readable):
    data = bytes(range(256)) * 4096                               # 1 MiB, cut at 700,000
    stand_in(files={"model.safetensors": data}, cut_after=700_000)
    if readable == "always":
        _readable_always(monkeypatch)
    monkeypatch.setattr(hf_download, "BATCH_TIME", 30.0)          # the cut comes mid-batch
    rf = _remote({"model.safetensors": data})[0]
    with hf_download.client(None) as http, pytest.raises(hf_download.DownloadError):
        hf_download.fetch_file(http, REPO, rf, tmp_path, _Never(), lambda n: None)
    assert (tmp_path / "model.safetensors.incomplete").read_bytes() == data[:700_000]


def test_what_has_arrived_is_handed_on_together(tmp_path, stand_in, monkeypatch):
    data = bytes(range(256)) * 16384                              # 4 MiB, sent at once
    stand_in(files={"model.safetensors": data})
    _readable_always(monkeypatch)
    monkeypatch.setattr(hf_download, "BATCH_TIME", 30.0)
    rf = _remote({"model.safetensors": data})[0]
    seen = []
    with hf_download.client(None) as http:
        hf_download.fetch_file(http, REPO, rf, tmp_path, _Never(), seen.append)
    # Up to 1 MiB at a time; one at a time would be 64 KiB reads.
    assert seen[-1] == len(data) and len(seen) <= 10, len(seen)


def test_on_a_slow_tls_link_only_a_whole_record_counts_as_arrived():
    """The start of a TLS record is on the wire before the rest of it: reading
    it would wait for the rest, which on a slow link takes long."""
    import socket
    import ssl
    ours, theirs = socket.socketpair()
    tls = ssl.create_default_context().wrap_socket(ours, server_hostname="hub.invalid",
                                                   do_handshake_on_connect=False)
    try:
        record = bytes([23, 3, 3]) + (100).to_bytes(2, "big") + b"x" * 100
        theirs.sendall(record[:50])
        _wait_for(lambda: hf_download._readable(tls))
        assert not hf_download._readable(tls, whole_record=True)
        theirs.sendall(record[50:])
        _wait_for(lambda: hf_download._readable(tls, whole_record=True))
    finally:
        tls.close()
        theirs.close()
