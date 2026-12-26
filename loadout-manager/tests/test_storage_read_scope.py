"""
GET /api/storage/{list,preview} and /storage/detail?type=filesystem read the data
directories only (docs/security-api-access.md, "Storage browsing").

Staying inside DATA_DIR is not enough (tests/test_storage_paths.py): it also holds
loadout-manager's own state and the backup runs, both with credentials in them,
and these routes are open to read-only keys and non-admin users.
"""

import os
from types import SimpleNamespace

import pytest

from test_api_access import CADDY_IP, _client, _make_key, access, enforce  # noqa: F401

SECRET = "hunter2-do-not-serve"
RUN = "20260101-010000"

# Stand-ins for what really sits there: scripts/backup.sh's copy of docker/.env,
# the assistant's provider keys, the VPN private key, Alertmanager's receivers,
# and the Hugging Face login token in the model servers' HF_HOME.
PRIVATE_FILES = (
    f"backups/{RUN}/docker-env",
    "loadout-manager/assistant.json",
    "loadout-manager/wireguard/private.key",
    "loadout-manager/alertmanager/alertmanager.yml",
)
TOKEN_FILES = ("models/hf-cache/token", "models/hf-cache/stored_tokens", "models/whisper/token")


@pytest.fixture
def data(lm, monkeypatch, tmp_path):
    from api import storage

    root = tmp_path / "srv-data"
    for rel in PRIVATE_FILES + TOKEN_FILES + ("authentik/redis/dump.rdb", "n8n/config"):
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"KEY={SECRET}\n")
    for rel in ("datasets/text/a.jsonl", "outputs/run1/log.txt", "models/vllm/m1/config.json",
                "checkpoints/kohya/c.json", "training/text/formatted/t.jsonl"):
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text('{"x": 1}\n')
    monkeypatch.setattr(storage, "DATA_DIR", root)
    monkeypatch.setattr(storage, "_get_partitions", lambda errors=None: [])
    return root


@pytest.fixture(params=["read-only key", "non-admin user"])
def caller(request, lm, enforce):
    """A client that may read, but may not read credentials (/api/secrets is 403)."""
    if request.param == "read-only key":
        from api import keys as keys_mod
        raw = _make_key(enforce, "ro")
        store = keys_mod._load_keys()
        store["ro"]["scope"] = "read-only"
        keys_mod._save_keys(store)
        client = lm.client
        client.headers.update({"X-API-Key": raw})
    else:
        client = _client(lm, CADDY_IP)
        client.headers.update({"X-Authentik-Username": "alice"})
    assert client.get("/api/secrets").status_code == 403
    return client


def _preview(client, path):
    return client.get("/api/storage/preview", params={"path": path, "n": 200})


def _list(client, path):
    return client.get("/api/storage/list", params={"path": path})


def _detail(client, name):
    return client.get("/api/storage/detail", params={"type": "filesystem", "name": name})


def _refused(response, status=403):
    assert response.status_code == status, response.text
    assert SECRET not in response.text


@pytest.mark.parametrize("path", PRIVATE_FILES + TOKEN_FILES + ("authentik/redis/dump.rdb", "n8n/config"))
@pytest.mark.parametrize("absolute", [False, True])
def test_private_files_cannot_be_previewed(data, caller, path, absolute):
    _refused(_preview(caller, str(data / path) if absolute else path))


@pytest.mark.parametrize("path", ["backups", f"backups/{RUN}", "loadout-manager",
                                  "loadout-manager/wireguard", "authentik", "n8n"])
def test_private_directories_cannot_be_listed(data, caller, path):
    for response in (_list(caller, path), _detail(caller, path)):
        _refused(response)
        assert "docker-env" not in response.text and "private.key" not in response.text


@pytest.mark.parametrize("path", [
    "datasets/../backups/{run}/docker-env",
    "datasets/text/../../loadout-manager/assistant.json",
    "./datasets/./../loadout-manager/assistant.json",
    "outputs/..//backups/{run}/docker-env",
])
def test_dot_dot_does_not_get_around_the_roots(data, caller, path):
    _refused(_preview(caller, path.format(run=RUN)))


@pytest.mark.parametrize("query", [
    "path=datasets%2F..%2Floadout-manager%2Fassistant.json",
    "path=datasets/%2e%2e/loadout-manager/assistant.json",
    "path=%2e%2e%2f%2e%2e%2floadout-manager%2fassistant.json",
])
def test_url_encoding_does_not_get_around_the_roots(data, caller, query):
    r = caller.get(f"/api/storage/preview?{query}")
    assert r.status_code in (400, 403) and SECRET not in r.text, r.text


def test_double_encoding_is_a_file_name_not_a_traversal(data, caller):
    r = caller.get("/api/storage/preview?path=datasets/%252e%252e/loadout-manager/assistant.json")
    _refused(r, 404)


def test_a_refusal_does_not_say_whether_the_file_exists(data, caller):
    there = _preview(caller, "loadout-manager/assistant.json")
    not_there = _preview(caller, "loadout-manager/no-such-file")
    assert there.status_code == not_there.status_code == 403
    assert there.json() == not_there.json()


@pytest.mark.parametrize("target", ["backups", "loadout-manager"])
def test_symlink_in_an_allowed_root_is_checked_at_its_target(data, caller, symlinks, target):
    os.symlink(data / target, data / "datasets" / "link")
    inside = next(p for p in PRIVATE_FILES if p.startswith(target))
    _refused(_preview(caller, "datasets/link" + inside[len(target):]))
    _refused(_list(caller, "datasets/link"))
    _refused(_detail(caller, "datasets/link"))
    os.symlink(data / inside, data / "outputs" / "file-link")
    _refused(_preview(caller, "outputs/file-link"))


def test_relative_symlink_to_a_private_file_is_refused(data, caller, symlinks):
    os.symlink("../../loadout-manager/assistant.json", data / "datasets" / "text" / "cfg.json")
    _refused(_preview(caller, "datasets/text/cfg.json"))


def test_symlink_to_a_token_is_refused(data, caller, symlinks):
    os.symlink(data / "models" / "hf-cache" / "token", data / "models" / "vllm" / "m1" / "notes.txt")
    _refused(_preview(caller, "models/vllm/m1/notes.txt"))


def test_an_allowed_root_that_links_to_a_private_one_is_refused(data, caller, symlinks):
    (data / "training").rename(data / "training.old")
    os.symlink(data / "loadout-manager", data / "training")
    _refused(_preview(caller, "training/assistant.json"))
    _refused(_list(caller, "training"))


def test_listing_shows_a_link_to_a_private_directory_as_a_link_only(data, caller, symlinks):
    os.symlink(data / "backups", data / "datasets" / "link")
    (entry,) = [f for f in _list(caller, "datasets").json()["files"] if f["name"] == "link"]
    assert entry["is_dir"] is False and entry["size"] == 0
    (item,) = [f for f in _detail(caller, "datasets").json()["items"] if f["name"] == "link"]
    assert item["is_dir"] is False and item["size_bytes"] == 0


def test_listing_survives_broken_and_looping_links(data, caller, symlinks):
    os.symlink("/models/gone-in-this-container", data / "models" / "vllm" / "current")
    os.symlink("loop", data / "models" / "vllm" / "loop")
    for response in (_list(caller, "models/vllm"), _detail(caller, "models/vllm")):
        assert response.status_code == 200, response.text


@pytest.mark.parametrize("path", ["", ".", "datasets/..", "{root}"])
def test_the_data_root_shows_the_readable_directories_only(data, caller, path):
    path = path.format(root=data)
    listed = {f["name"] for f in _list(caller, path).json()["files"]}
    detailed = {f["name"] for f in _detail(caller, path).json()["items"]}
    assert listed == detailed == {"datasets", "outputs", "models", "checkpoints", "training"}


@pytest.mark.parametrize("path", ["datasets/text/a.jsonl", "outputs/run1/log.txt",
                                  "models/vllm/m1/config.json", "checkpoints/kohya/c.json",
                                  "training/text/formatted/t.jsonl"])
def test_data_directories_still_work(data, caller, path):
    for spelled in (path, str(data / path)):
        assert _preview(caller, spelled).json()["lines"] == ['{"x": 1}']
    parent = path.rsplit("/", 1)[0]
    assert _list(caller, parent).status_code == 200
    assert _detail(caller, parent).status_code == 200


def test_symlink_between_data_directories_still_works(data, caller, symlinks):
    os.symlink(data / "models" / "vllm" / "m1", data / "checkpoints" / "base")
    assert _preview(caller, "checkpoints/base/config.json").status_code == 200
    (entry,) = [f for f in _list(caller, "checkpoints").json()["files"] if f["name"] == "base"]
    assert entry["is_dir"] is True


def test_an_admin_cannot_read_them_through_storage_either(data, lm, enforce):
    lm.client.headers.update({"X-API-Key": _make_key(enforce, "admin")})
    _refused(_preview(lm.client, "loadout-manager/assistant.json"))
    _refused(_list(lm.client, "backups"))


def test_refused_with_enforcement_off_too(data, lm, access):
    _refused(_preview(lm.client, f"backups/{RUN}/docker-env"))


def test_summary_says_which_directories_can_be_opened(data, caller, monkeypatch):
    from api import storage
    monkeypatch.setattr(storage, "_minio", lambda: None)
    monkeypatch.setattr(storage, "_have_psycopg2", False)

    async def no_qdrant(partitions):
        return []
    monkeypatch.setattr(storage, "_get_qdrant_collections", no_qdrant)
    rows = caller.get("/api/storage/summary").json()["collections"]["filesystem"]
    assert {r["name"]: r["browsable"] for r in rows} == {
        "models": True, "datasets": True, "checkpoints": True, "backups": False}


# ── preview reads a bounded amount ───────────────────────────────────────────

@pytest.fixture
def preview(data, lm, access, monkeypatch):
    from api import storage
    monkeypatch.setattr(storage, "PREVIEW_MAX_BYTES", 100, raising=False)

    def run(content: bytes, n: int = 3):
        (data / "datasets" / "p.txt").write_bytes(content)
        r = lm.client.get("/api/storage/preview", params={"path": "datasets/p.txt", "n": n})
        assert r.status_code == 200, r.text
        return r.json()
    return run


def test_one_huge_line_is_cut_at_the_byte_cap(preview):
    body = preview(b"a" * 100_000)
    assert body["lines"] == ["a" * 100] and body["truncated"] is True


def test_many_lines_are_cut_at_the_byte_cap(preview):
    body = preview(b"123456789\n" * 1000, n=200)
    assert body["lines"] == ["123456789"] * 10 and body["truncated"] is True


def test_the_cap_may_split_a_character(preview):
    body = preview("é".encode() * 100 + b"\n")
    assert body["lines"] == ["é" * 50] and body["truncated"] is True
    assert preview(b"x" + "é".encode() * 100)["lines"] == ["x" + "é" * 49]


def test_a_large_file_whose_first_lines_fit_is_not_truncated(preview):
    body = preview(b"one\ntwo\n" + b"z" * 1000, n=2)
    # The file goes past the cap, so how many lines it has is not known.
    assert body == {"path": "datasets/p.txt", "lines": ["one", "two"], "total_lines": None,
                    "truncated": False}


@pytest.mark.parametrize("content,lines,total", [
    (b"", [], 0),
    (b"\n", [""], 1),
    (b"one", ["one"], 1),
    (b"one\n", ["one"], 1),
    (b"one\ntwo", ["one", "two"], 2),
    (b"one\ntwo\n", ["one", "two"], 2),
    (b"one\r\ntwo\rthree\n", ["one", "two", "three"], 3),
    # U+2028 is legal inside a JSON string: not a line break
    ('{"a": "x\u2028y"}\n'.encode(), ['{"a": "x\u2028y"}'], 1),
    (b"1\n2\n3\n4\n5\n", ["1", "2", "3"], 5),
    (b"1\n2\n3\n4\n5", ["1", "2", "3"], 5),
])
def test_small_files_read_as_before(preview, content, lines, total):
    body = preview(content)
    assert (body["lines"], body["total_lines"], body["truncated"]) == (lines, total, False)


def test_total_lines_does_not_depend_on_n(preview):
    assert preview(b"1\n2\n3\n", n=0)["total_lines"] == 3


@pytest.mark.parametrize("content,total", [
    (b"123456789\n" * 10, 10),           # exactly the cap: all of it was read
    (b"123456789\n" * 10 + b"x", None),  # one byte more
])
def test_total_lines_is_unknown_past_the_cap(preview, content, total):
    assert preview(content)["total_lines"] == total


def test_the_real_cap_is_finite():
    from api import storage
    assert 64 * 1024 <= storage.PREVIEW_MAX_BYTES <= 1024 * 1024


def test_delete_scope_is_unchanged(data, lm, access, monkeypatch):
    from api import storage
    monkeypatch.setattr(storage.services_api, "docker_client",
                        SimpleNamespace(containers=SimpleNamespace(list=lambda: [])))
    assert storage.DELETABLE_ROOTS == ("datasets", "outputs")
    for path in ("training/text/formatted/t.jsonl", "loadout-manager/assistant.json"):
        assert lm.client.delete("/api/storage/file", params={"path": path}).status_code == 403
        assert (data / path).exists()


# ── a listing of something that changes under it, or is not a directory ──────

@pytest.fixture
def vanishing(data, monkeypatch):
    """datasets/gone.txt (or the link datasets/gone-link) is removed after the
    directory has been read and before the entry is stat'ed."""
    from api import storage
    real = storage._entries

    def entries(directory):
        for entry, follow in real(directory):
            if entry.name.startswith("gone"):
                entry.unlink()
            yield entry, follow
    monkeypatch.setattr(storage, "_entries", entries)

    (data / "datasets" / "gone.txt").write_text("x\n")
    (data / "datasets" / "gone-link").symlink_to(data / "datasets" / "nowhere")
    return data


def test_list_skips_an_entry_that_vanishes(vanishing, lm, access):
    r = _list(lm.client, "datasets")
    assert r.status_code == 200, r.text
    assert [f["name"] for f in r.json()["files"]] == ["text"]


def test_detail_skips_an_entry_that_vanishes(vanishing, lm, access):
    r = _detail(lm.client, "datasets")
    assert r.status_code == 200, r.text
    assert [i["name"] for i in r.json()["items"]] == ["text"]
    assert r.json()["meta"]["item_count"] == 1


def test_list_of_a_file_is_404(data, lm, access):
    r = _list(lm.client, "datasets/text/a.jsonl")
    assert (r.status_code, r.json()["detail"]["message"]) == (404, "Path not found")


def test_detail_of_a_file_is_404(data, lm, access):
    r = _detail(lm.client, "datasets/text/a.jsonl")
    assert (r.status_code, r.json()["detail"]["message"]) == (
        404, "Directory not found: datasets/text/a.jsonl")
