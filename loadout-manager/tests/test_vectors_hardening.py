"""#243: list_collections bounds its fan-out, and 503 details never carry the Qdrant URL."""

import asyncio

import httpx
import pytest
from fastapi import HTTPException

SECRET_URL = "http://qdrant-internal.example:6333"


class _Resp:
    def __init__(self, names):
        self._names = names

    def raise_for_status(self):
        pass

    def json(self):
        return {"result": {"collections": [{"name": n} for n in self._names]}}


@pytest.fixture
def vectors(main_module):
    # Imported lazily: api.* must load after conftest has stubbed pynvml/docker.
    from api import vectors
    return vectors


def _fake_client(names=(), error=None):
    class Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, **kw):
            if error:
                raise error
            return _Resp(names)

        async def delete(self, url, **kw):
            raise error

    return Client


def test_list_collections_bounds_concurrency(vectors, monkeypatch):
    names = [f"c{i}" for i in range(40)]
    monkeypatch.setattr(vectors.httpx, "AsyncClient", _fake_client(names))
    state = {"now": 0, "peak": 0}

    async def summary(client, name):
        state["now"] += 1
        state["peak"] = max(state["peak"], state["now"])
        await asyncio.sleep(0.005)
        state["now"] -= 1
        return {"name": name, "count": 0, "dimension": None}

    monkeypatch.setattr(vectors, "_collection_summary", summary)
    out = asyncio.run(vectors.list_collections())
    assert len(out["collections"]) == 40
    assert 1 < state["peak"] <= vectors._SUMMARY_FANOUT_LIMIT


def test_list_collections_503_has_no_url(vectors, monkeypatch):
    err = httpx.ConnectError(f"connection refused to {SECRET_URL}")
    monkeypatch.setattr(vectors.httpx, "AsyncClient", _fake_client(error=err))
    with pytest.raises(HTTPException) as e:
        asyncio.run(vectors.list_collections())
    assert e.value.status_code == 503
    assert "qdrant-internal" not in e.value.detail and "6333" not in e.value.detail


def test_delete_collection_503_has_no_url(vectors, monkeypatch):
    err = httpx.ConnectError(f"connection refused to {SECRET_URL}")
    monkeypatch.setattr(vectors.httpx, "AsyncClient", _fake_client(error=err))
    with pytest.raises(HTTPException) as e:
        asyncio.run(vectors.delete_collection("docs"))
    assert e.value.status_code == 503
    assert "qdrant-internal" not in e.value.detail


def _qdrant(vectors, monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(vectors.httpx, "AsyncClient", lambda *a, **k: real(
        *a, **{**k, "transport": httpx.MockTransport(handler)}))


def test_a_failing_qdrant_is_not_read_as_having_no_collections(vectors, monkeypatch):
    _qdrant(vectors, monkeypatch, lambda request: httpx.Response(500, json={"status": "error"}))
    with pytest.raises(HTTPException) as caught:
        asyncio.run(vectors.list_collections())
    assert caught.value.status_code == 503


@pytest.mark.parametrize("info", [httpx.Response(200, text="<html>"),
                                  httpx.Response(200, json=["not", "an", "object"])],
                         ids=["not json", "not an object"])
def test_a_collection_whose_info_cannot_be_read_is_still_listed(vectors, monkeypatch, info):
    def handler(request):
        if request.url.path == "/collections":
            return httpx.Response(200, json={"result": {"collections": [
                "not an entry", {"other": 1}, {"name": "docs"}]}})
        return info
    _qdrant(vectors, monkeypatch, handler)
    assert asyncio.run(vectors.list_collections()) == {
        "collections": [{"name": "docs", "count": None, "dimension": None}]}


def test_a_refused_search_is_not_answered_with_qdrants_error(vectors, monkeypatch):
    _qdrant(vectors, monkeypatch, lambda request: httpx.Response(400, json={"status": "bad"}))
    with pytest.raises(HTTPException) as caught:
        asyncio.run(vectors.search_vectors("docs", [0.1], limit=10))
    assert caught.value.status_code == 502
