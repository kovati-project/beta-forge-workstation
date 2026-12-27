"""GPU reservations without device_ids: a custom loadout claims what compose takes."""

import json

import pytest

ALL = ["0", "1", "2", "3"]


@pytest.fixture
def loadouts(lm, monkeypatch):
    monkeypatch.setattr(lm.main.custom_loadouts, "GPU_COUNT", 4)
    return lm.main.custom_loadouts


def _catalog(loadouts, tmp_path, **reservations):
    """A catalog of one nvidia service per keyword, reserving that."""
    services = {name: {"deploy": {"resources": {"reservations": {"devices": [
        {"driver": "nvidia", "capabilities": ["gpu"], **extra}]}}}}
        for name, extra in reservations.items()}
    path = tmp_path / "compose.test.yml"
    path.write_text(json.dumps({"services": services}))     # JSON is YAML
    return loadouts.compose_catalog(tmp_path, [path.name])


@pytest.mark.parametrize("reservation, gpus, counted", [
    ({}, ALL, False),
    ({"count": -1}, ALL, False),
    ({"count": "-1"}, ALL, False),
    ({"count": "all"}, ALL, False),
    ({"count": "ALL"}, ALL, False),
    ({"count": "${GPUS:-1}"}, ALL, False),
    ({"count": "4"}, ALL, False),
    ({"count": "2"}, ["0", "1"], True),
    ({"count": 1}, ["0"], True),
    ({"count": 0}, [], False),
    ({"device_ids": ["2"]}, ["2"], False),
], ids=str)
def test_what_a_reservation_takes(loadouts, tmp_path, reservation, gpus, counted):
    entry = _catalog(loadouts, tmp_path, model=reservation)["model"]
    assert entry["gpus"] == gpus
    assert entry["counted"] is counted


def _normalize(loadouts, catalog, services, others=None):
    builtins = {"on-gpu3": {"exclusive_gpus": [3]}, "cpu": {}}
    spec = {"description": "d", "services": services, "vram_required_gb": 1}
    return loadouts.normalize("mine", spec, builtins, catalog, others)[0]


def test_an_uncounted_service_needs_vram_and_conflicts(loadouts, tmp_path):
    catalog = _catalog(loadouts, tmp_path, model={})
    profile = _normalize(loadouts, catalog, ["model"])
    assert profile["exclusive_gpus"] == ALL
    assert profile["incompatible_with"] == ["on-gpu3"]
    with pytest.raises(loadouts.LoadoutError, match="vram_required_gb must be a positive"):
        loadouts.normalize("mine", {"description": "d", "services": ["model"]}, {}, catalog)


def test_a_counted_service_conflicts_with_every_gpu_loadout(loadouts, tmp_path):
    """Which GPU it gets is not written down, so any of them may be taken."""
    catalog = _catalog(loadouts, tmp_path, model={"count": 1}, named={"device_ids": ["2"]})
    others = loadouts._others({"theirs": {"services": ["named"]}}, catalog, set())
    profile = _normalize(loadouts, catalog, ["model"], others)
    assert profile["incompatible_with"] == ["on-gpu3", "theirs"]
    assert profile["exclusive_gpus"] == ["0"]           # the VRAM gate still asks one card
    # ...and the other way round
    others = loadouts._others({"theirs": {"services": ["model"]}}, catalog, set())
    assert _normalize(loadouts, catalog, ["named"], others)["incompatible_with"] == ["theirs"]
