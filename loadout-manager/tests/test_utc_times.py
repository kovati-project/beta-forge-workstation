"""Times the API sends for the UI carry a zone.

A time without one is read by the browser as its own local time, so a UTC time
was shown off by the UTC offset.
"""
from datetime import datetime, timedelta, timezone

import pytest


def _is_utc_now(text):
    at = datetime.fromisoformat(text.replace("Z", "+00:00"))
    assert at.utcoffset() == timedelta(0), text
    assert abs(datetime.now(timezone.utc) - at) < timedelta(minutes=5), text
    return text.endswith("Z")


@pytest.mark.parametrize("route", ["health", "services", "diagnostics"])
def test_operations_timestamps_say_utc(api, monkeypatch, route):
    from api import runtime

    async def answer(*args, **kwargs):
        return {}

    monkeypatch.setattr(runtime, "docker_version", answer)
    monkeypatch.setattr(runtime, "container_states", answer)
    r = api.client.get(f"/api/operations/{route}")
    assert r.status_code == 200, r.text
    assert _is_utc_now(r.json()["timestamp"])


def test_file_modification_times_say_utc(api, monkeypatch, tmp_path):
    from api import storage

    (tmp_path / "datasets").mkdir()
    (tmp_path / "datasets" / "a.txt").write_text("x")
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path)
    r = api.client.get("/api/storage/detail",
                       params={"type": "filesystem", "name": str(tmp_path / "datasets")})
    assert r.status_code == 200, r.text
    assert _is_utc_now(r.json()["items"][0]["modified"])
