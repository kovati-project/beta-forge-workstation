"""GET /api/metrics/system reports RAM in GiB and storage in TiB (#722).

The field names say `_gb` and `_tb`, but the divisors are binary: the UI labels
the figures GiB and TiB. These tests pin the divisors, so a change to decimal
units (/ 1e9, / 1e12) fails here and the labels can be changed with it.
"""

import shutil
from types import SimpleNamespace

import pytest

GIB = 1024 ** 3
TIB = 1024 ** 4


@pytest.fixture
def system(lm, monkeypatch):
    from api import metrics
    monkeypatch.setattr(metrics.psutil, "virtual_memory",
                        lambda: SimpleNamespace(used=GIB, total=512 * GIB))
    monkeypatch.setattr(shutil, "disk_usage",
                        lambda path: SimpleNamespace(total=8 * TIB, used=TIB, free=7 * TIB))

    def get():
        r = lm.client.get("/api/metrics/system")
        assert r.status_code == 200
        return r.json()
    return get


def test_ram_is_gib(system):
    body = system()
    assert body["ram_used_gb"] == 1.0           # 1 GiB in -> 1.0 out (1.1 if / 1e9)
    assert body["ram_total_gb"] == 512.0        # 549.8 if / 1e9


def test_storage_is_tib(system):
    body = system()
    assert body["storage_used_tb"] == 1.0       # 1 TiB in -> 1.0 out (1.1 if / 1e12)
    assert body["storage_used_pct"] == 12.5


def test_storage_percent_counts_reserved_blocks_as_used(system, monkeypatch):
    # as ext4 reports it: 85 used, 5 of the other 15 reserved for root
    monkeypatch.setattr(shutil, "disk_usage",
                        lambda path: SimpleNamespace(total=100 * TIB, used=85 * TIB,
                                                     free=10 * TIB))
    body = system()
    assert body["storage_used_pct"] == 90.0
    assert body["storage_used_tb"] == 90.0


def test_storage_is_the_data_disk_not_the_containers_own(system, monkeypatch, tmp_path):
    from api import operations
    models = tmp_path / "models"        # stands for /data/models, mounted from the host
    models.mkdir()
    monkeypatch.setattr(operations, "DATA_PROBE_PATHS", (str(models), str(tmp_path)))

    def disk_usage(path):
        used = 6 if str(path) == str(models) else 1
        return SimpleNamespace(total=8 * TIB, used=used * TIB, free=(8 - used) * TIB)
    monkeypatch.setattr(shutil, "disk_usage", disk_usage)
    body = system()
    assert (body["storage_used_tb"], body["storage_used_pct"]) == (6.0, 75.0)
