"""DELETE /api/vectors/collections/{name} tells three outcomes apart: certainly not
deleted, not known (``detail.outcome_unknown``), and already gone (404)."""

import httpx
import pytest

NOT_CONFIRMED = "; the collection may or may not have been deleted"
DEEP = "[" * 200_000 + "]" * 200_000


def _delete(api, monkeypatch, answer):
    """The answer of the API when Qdrant answers with `answer`, a response or the
    exception of httpx that sending or reading raises; and the requests sent."""
    from api import vectors
    sent = []

    def handler(request):
        sent.append(request.method)
        if isinstance(answer, type):
            raise answer("made up", request=request)
        return httpx.Response(answer[0], **answer[1])

    real = httpx.AsyncClient
    monkeypatch.setattr(vectors.httpx, "AsyncClient", lambda *a, **k: real(
        *a, **{**k, "transport": httpx.MockTransport(handler)}))
    response = api.client.delete("/api/vectors/collections/docs")
    assert sent == ["DELETE"]           # never a second time by itself
    return response.status_code, response.json()["detail"]


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ConnectTimeout])
def test_never_sent_is_not_deleted(api, monkeypatch, error):
    assert _delete(api, monkeypatch, error) == (503, {"message": "Qdrant unavailable"})


@pytest.mark.parametrize("status", [400, 401, 403, 409, 429])
def test_a_refusal_is_not_deleted(api, monkeypatch, status):
    answer = (status, {"json": {"status": {"error": "made up"}}})
    assert _delete(api, monkeypatch, answer) == (502, {
        "message": f"Qdrant refused the delete (HTTP {status}); see the loadout-manager log"})


# Sent, and then no answer: none in time, the connection cut before or during it.
@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.WriteTimeout, httpx.ReadError,
                                   httpx.WriteError, httpx.RemoteProtocolError])
def test_no_answer_is_not_known(api, monkeypatch, error):
    assert _delete(api, monkeypatch, error) == (503, {
        "message": "No answer from Qdrant" + NOT_CONFIRMED, "outcome_unknown": True})


@pytest.mark.parametrize("status", [408, 500, 502, 503, 504])
def test_a_timeout_or_error_of_qdrant_is_not_known(api, monkeypatch, status):
    assert _delete(api, monkeypatch, (status, {"text": "made up"})) == (502, {
        "message": f"Qdrant answered HTTP {status} (see the loadout-manager log)" + NOT_CONFIRMED,
        "outcome_unknown": True})


@pytest.mark.parametrize("answer", [
    (200, {"text": "<html>a page</html>"}),
    (200, {"json": {"result": "yes"}}),
    (200, {"text": DEEP}),
    (302, {"headers": {"location": "http://elsewhere.invalid/"}}),
    (404, {"text": "<html>a page</html>"}),
    (404, {"text": DEEP}),
], ids=["page", "other json", "too deep", "redirect", "404 page", "404 too deep"])
def test_an_answer_that_is_not_qdrants_is_not_known(api, monkeypatch, answer):
    assert _delete(api, monkeypatch, answer) == (502, {
        "message": "Qdrant returned an invalid response" + NOT_CONFIRMED, "outcome_unknown": True})


@pytest.mark.parametrize("answer", [
    (404, {"json": {"status": {"error": "Not found"}}}),
    (200, {"json": {"result": False}}),
], ids=["404", "result false"])
def test_a_collection_that_is_not_there_is_already_gone(api, monkeypatch, answer):
    assert _delete(api, monkeypatch, answer) == (404, {"message": "Collection docs not found"})
