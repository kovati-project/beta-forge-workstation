"""
#153: GET /api/services/{name}/logs runs the Docker call off the event loop,
caps n, and can return a text/plain attachment.
#136: /api/storage/summary partitions are real, deduplicated block devices.
"""

import threading
from pathlib import Path
from collections import namedtuple
from types import SimpleNamespace

import pytest

Part = namedtuple("Part", "device mountpoint fstype opts")


class LogContainer:
    name = "vllm-a"
    id = "a" * 64
    status = "running"
    attrs = {"Mounts": []}

    def __init__(self):
        self.calls = []
        self.thread = None

    def logs(self, tail=200, timestamps=False, **kw):
        self.calls.append(tail)
        self.thread = threading.current_thread()
        return b"2026-01-01T00:00:00Z one\n2026-01-01T00:00:01Z two\n"


@pytest.fixture
def logs_api(api, monkeypatch):
    from api import services

    c = LogContainer()
    monkeypatch.setattr(services, "_get_container", lambda name: c)
    return SimpleNamespace(client=api.client, container=c, services=services)


def test_logs_runs_in_a_worker_thread(logs_api):
    r = logs_api.client.get("/api/services/vllm-a/logs", params={"n": 5})
    assert r.status_code == 200
    assert r.json()["logs"] == ["2026-01-01T00:00:00Z one", "2026-01-01T00:00:01Z two"]
    assert logs_api.container.calls == [5]
    assert logs_api.container.thread is not threading.main_thread()


def test_logs_n_at_the_cap_is_accepted(logs_api):
    r = logs_api.client.get("/api/services/vllm-a/logs", params={"n": 20000})
    assert r.status_code == 200
    assert logs_api.container.calls == [20000]


@pytest.mark.parametrize("n", [20001, 100000, 10**9, 0, -1])
def test_logs_n_out_of_range_is_400_and_never_reaches_docker(logs_api, n):
    r = logs_api.client.get("/api/services/vllm-a/logs", params={"n": n})
    assert r.status_code == 400
    assert "20000" in r.json()["detail"]
    assert logs_api.container.calls == []


def test_ui_max_log_option_matches_the_backend_cap(logs_api):
    """ServiceCard's "Max" export option must not exceed what the API accepts."""
    import re
    jsx = (Path(__file__).resolve().parents[2] / "ui/src/components/ServiceCard.jsx").read_text()
    m = re.search(r"value:\s*(\d+),\s*label:\s*'Max \((\d+)\)'", jsx)
    assert m, "Max option not found in ServiceCard.jsx"
    assert int(m.group(1)) == int(m.group(2)) == logs_api.services.MAX_LOG_LINES


def test_logs_download_is_a_plain_text_attachment(logs_api):
    r = logs_api.client.get("/api/services/vllm-a/logs", params={"n": 10, "download": 1})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    assert r.headers["content-disposition"] == 'attachment; filename="vllm-a.log"'
    assert r.text == "2026-01-01T00:00:00Z one\n2026-01-01T00:00:01Z two\n"


# ── storage summary ─────────────────────────────────────────────────────────

@pytest.fixture
def partitions(api, monkeypatch, tmp_path):
    from api import storage

    real_dir = tmp_path / "mnt-real"
    real_dir.mkdir()
    mps = tmp_path / "nvidia-cuda-mps-control"
    mps.write_text("x")
    data_mount = tmp_path / "mnt-bind"
    data_mount.mkdir()
    listing = [
        Part("/dev/nvme0n1p2", str(real_dir), "ext4", "rw"),
        Part("/dev/nvme0n1p2", str(data_mount), "ext4", "rw"),      # bind of same device
        Part("/dev/nvme0n1p2", str(mps), "ext4", "ro"),             # bind-mounted file
        Part("overlay", "/", "overlay", "rw"),
        Part("tmpfs", "/dev", "tmpfs", "rw"),
        Part("proc", "/proc", "proc", "rw"),
        Part("sysfs", "/sys", "sysfs", "rw"),
        Part("nsfs", "/run/netns/x", "nsfs", "rw"),
        Part("/dev/sdb1", str(tmp_path), "xfs", "rw"),
        Part("/dev/mapper/x", "/also-a-device-but-pseudo", "tmpfs", "rw"),
    ]
    fake = SimpleNamespace(
        disk_partitions=lambda all=False: listing,
        disk_usage=lambda mp: SimpleNamespace(total=100, used=40, free=60, percent=40.0),
    )
    monkeypatch.setattr(storage, "psutil", fake, raising=False)
    monkeypatch.setattr(storage, "_have_psutil", True)
    return SimpleNamespace(storage=storage, real_dir=real_dir)


def test_partitions_drop_pseudo_filesystems_files_and_duplicates(partitions):
    parts = partitions.storage._get_partitions()
    assert [(p["device"], p["fstype"]) for p in parts] == [
        ("/dev/nvme0n1p2", "ext4"), ("/dev/sdb1", "xfs")]
    assert parts[0]["mountpoint"] == str(partitions.real_dir)    # first mount of a device wins
    assert not any("nvidia-cuda-mps-control" in p["mountpoint"] for p in parts)


def test_summary_endpoint_returns_only_real_partitions(api, partitions):
    r = api.client.get("/api/storage/summary")
    assert r.status_code == 200
    assert {p["device"] for p in r.json()["partitions"]} == {"/dev/nvme0n1p2", "/dev/sdb1"}
