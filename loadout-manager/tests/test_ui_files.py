"""The built UI is served so that a deploy is picked up: HTML is checked on every
use, hashed assets are kept, and a file that is gone is a 404."""

import pytest
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.routing import Mount

from api.ui_files import IMMUTABLE, UIFiles


@pytest.fixture
def client(tmp_path):
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html><body>ui</body></html>")
    (tmp_path / "assets" / "index-abc123.js").write_text("export {};")
    (tmp_path / "plain.js").write_text("export {};")    # no hash in its name
    return TestClient(Starlette(routes=[Mount("/", UIFiles(directory=str(tmp_path), html=True))]))


@pytest.mark.parametrize("path,cache", [
    ("/", "no-cache"),
    ("/index.html", "no-cache"),
    ("/plain.js", "no-cache"),
    ("/assets/index-abc123.js", IMMUTABLE),
])
def test_cache_headers_also_on_304(client, path, cache):
    first = client.get(path)
    assert first.status_code == 200
    assert first.headers["cache-control"] == cache

    again = client.get(path, headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304
    assert again.headers["cache-control"] == cache


@pytest.mark.parametrize("path", ["/assets/Help-gone.js", "/assets/Help-gone.css"])
def test_a_missing_asset_is_a_404_not_the_index(client, path):
    r = client.get(path)
    assert r.status_code == 404
    assert "<html>" not in r.text
    assert "cache-control" not in r.headers
