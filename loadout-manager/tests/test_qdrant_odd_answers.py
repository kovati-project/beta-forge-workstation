"""Qdrant's address answers 200 with something that is not Qdrant's answer (a proxy's
page, other JSON): an error that says so, never "nothing there", "deleted" or a bare 500."""

import httpx
import pytest

INVALID = "Qdrant returned an invalid response"
NOT_CONFIRMED = "; the collection may or may not have been deleted"
ODD = {
    "a page": {"text": "<html>secret-page</html>"},
    "empty object": {"json": {}},
    "list": {"json": ["secret-page"]},
    "null": {"json": None},
    "result null": {"json": {"result": None}},
    "result text": {"json": {"result": "secret-page"}},
}
odd = pytest.mark.parametrize("answer", ODD.values(), ids=ODD.keys())


def _qdrant(monkeypatch, handler):
    from api import vectors
    real = httpx.AsyncClient
    monkeypatch.setattr(vectors.httpx, "AsyncClient", lambda *a, **k: real(
        *a, **{**k, "transport": httpx.MockTransport(handler)}))


def _says(response, status, text):
    assert response.status_code == status, response.text
    assert response.json()["detail"]["message"].startswith(text)
    assert "secret-page" not in response.text


@odd
def test_collections(api, monkeypatch, answer):
    _qdrant(monkeypatch, lambda request: httpx.Response(200, **answer))
    _says(api.client.get("/api/vectors/collections"), 502, INVALID)


@pytest.mark.parametrize("listed", [None, ["x"], [{"id": 1}]], ids=["none", "texts", "no names"])
def test_collections_without_names(api, monkeypatch, listed):
    from api import storage
    monkeypatch.setattr(storage, "_minio", lambda: None)
    monkeypatch.setattr(storage, "_have_psycopg2", False)
    _qdrant(monkeypatch, lambda request: httpx.Response(200, json={"result": {"collections": listed}}))
    _says(api.client.get("/api/vectors/collections"), 502, INVALID)
    assert api.client.get("/api/storage/summary").json()["errors"]["qdrant"] == INVALID


@pytest.mark.parametrize("answer", [{"text": "<html>secret-page</html>"}, {"json": {"error": "secret-page"}}],
                         ids=["a page", "other json"])
def test_a_404_that_is_not_qdrants_is_not_a_missing_collection(api, monkeypatch, answer):
    _qdrant(monkeypatch, lambda request: httpx.Response(404, **answer))
    _says(api.client.delete("/api/vectors/collections/docs"), 502, INVALID + NOT_CONFIRMED)
    _says(api.client.post("/api/vectors/search", params={"collection": "docs"}, json=[0.1]), 502, INVALID)
    _says(api.client.get("/api/storage/detail", params={"type": "qdrant", "name": "docs"}), 502, INVALID)


def test_qdrants_own_404_is_a_missing_collection(api, monkeypatch):
    _qdrant(monkeypatch, lambda request: httpx.Response(404, json={"status": {"error": "Not found"}, "time": 0}))
    _says(api.client.delete("/api/vectors/collections/docs"), 404, "Collection docs not found")
    _says(api.client.post("/api/vectors/search", params={"collection": "docs"}, json=[0.1]), 404,
          "Collection docs not found")
    _says(api.client.get("/api/storage/detail", params={"type": "qdrant", "name": "docs"}), 404,
          "Collection not found: docs")


@pytest.mark.parametrize("info", [{}, {"points_count": "many"}], ids=["empty", "text"])
def test_an_unknown_number_of_points_is_not_zero(api, monkeypatch, info):
    _qdrant(monkeypatch, lambda request: httpx.Response(200, json={"result": info}))
    r = api.client.get("/api/storage/detail", params={"type": "qdrant", "name": "docs"})
    assert r.status_code == 200 and r.json()["meta"]["points_count"] is None


@odd
def test_search(api, monkeypatch, answer):
    _qdrant(monkeypatch, lambda request: httpx.Response(200, **answer))
    _says(api.client.post("/api/vectors/search", params={"collection": "docs"}, json=[0.1]), 502, INVALID)


def test_a_search_with_no_hits_is_still_an_answer(api, monkeypatch):
    body = {"result": [], "status": "ok", "time": 0.1}
    _qdrant(monkeypatch, lambda request: httpx.Response(200, json=body))
    r = api.client.post("/api/vectors/search", params={"collection": "docs"}, json=[0.1])
    assert (r.status_code, r.json()) == (200, body)


@odd
def test_delete_is_not_reported_as_done(api, monkeypatch, answer):
    from api import activity
    _qdrant(monkeypatch, lambda request: httpx.Response(200, **answer))
    activity.activity_log.clear()
    _says(api.client.delete("/api/vectors/collections/docs"), 502, INVALID + NOT_CONFIRMED)
    assert [e["detail"] for e in activity.activity_log] == [
        "delete of a collection may have failed: Qdrant returned an invalid response"]


@odd
def test_storage_detail(api, monkeypatch, answer):
    _qdrant(monkeypatch, lambda request: httpx.Response(200, **answer))
    _says(api.client.get("/api/storage/detail", params={"type": "qdrant", "name": "docs"}), 502, INVALID)


@odd
def test_storage_summary_names_qdrant(api, monkeypatch, answer):
    from api import storage
    monkeypatch.setattr(storage, "_minio", lambda: None)
    monkeypatch.setattr(storage, "_have_psycopg2", False)
    _qdrant(monkeypatch, lambda request: httpx.Response(200, **answer))
    body = api.client.get("/api/storage/summary").json()
    assert body["collections"]["qdrant"] == []
    assert body["errors"]["qdrant"] == INVALID


@pytest.mark.parametrize("info", [["x"], {"config": ["x"]}, {"config": {"params": ["x"]}},
                                  {"config": {"params": {"vectors": {"a": {"size": [1]}}}}}],
                         ids=["info", "config", "params", "size"])
def test_one_odd_collection_does_not_fail_the_lists(api, monkeypatch, info):
    from api import storage
    monkeypatch.setattr(storage, "_minio", lambda: None)
    monkeypatch.setattr(storage, "_have_psycopg2", False)

    def handler(request):
        if request.url.path == "/collections":
            return httpx.Response(200, json={"result": {"collections": [{"name": "docs"}]}})
        return httpx.Response(200, json={"result": info})
    _qdrant(monkeypatch, handler)
    assert api.client.get("/api/vectors/collections").json() == {
        "collections": [{"name": "docs", "count": None, "dimension": None}]}
    body = api.client.get("/api/storage/summary").json()
    assert "qdrant" not in body.get("errors", {})
    row, = body["collections"]["qdrant"]
    assert row["name"] == "docs" and ("error" in row) == isinstance(info, list)
    assert row["points_count"] is None
