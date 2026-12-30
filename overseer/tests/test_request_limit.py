"""A size limit for requests (overseer/api.py), applied while the body is received."""

import json

import httpx
import pytest
from test_api import AUTH, client  # noqa: F401  (client is a fixture)

from overseer.api import MAX_REQUEST_BYTES

CHUNK = 64 * 1024
ROUTES = ["/tasks", "/tasks/x/message", "/tasks/x/decision"]


def _json_of(size):
    """A new task's JSON, padded with an unused field to exactly `size` bytes."""
    head, tail = b'{"task": "create hello.py", "pad": "', b'"}'
    return head + b"a" * (size - len(head) - len(tail)) + tail


async def _send(app, path, body, declared=False, headers=AUTH):
    """POST `body` in CHUNK pieces; the answer and how many pieces were taken."""
    taken = 0

    async def pieces():
        nonlocal taken
        for at in range(0, len(body), CHUNK):
            taken += 1
            yield body[at:at + CHUNK]

    sent = {"Content-Type": "application/json", **headers}
    if declared:
        sent["Content-Length"] = str(len(body))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post(path, content=pieces(), headers=sent)
    return r, taken


def _assert_refused(r):
    assert r.status_code == 413, r.text
    assert r.json() == {"detail": f"request too large (limit {MAX_REQUEST_BYTES} bytes)"}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ROUTES)
async def test_declared_length_over_the_limit_is_refused_before_reading(client, path):  # noqa: F811
    r, taken = await _send(client.app, path, _json_of(2 * MAX_REQUEST_BYTES), declared=True)

    _assert_refused(r)
    assert taken == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ROUTES)
async def test_body_without_length_is_cut_off_at_the_limit(client, path):  # noqa: F811
    r, taken = await _send(client.app, path, _json_of(4 * MAX_REQUEST_BYTES))

    _assert_refused(r)
    assert taken == MAX_REQUEST_BYTES // CHUNK + 1    # the piece that passed the limit is the last


@pytest.mark.asyncio
@pytest.mark.parametrize("declared", [True, False])
async def test_the_limit_itself_is_accepted_and_one_byte_more_is_not(client, declared):  # noqa: F811
    for size, status in ((MAX_REQUEST_BYTES, 201), (MAX_REQUEST_BYTES + 1, 413)):
        r, _ = await _send(client.app, "/tasks", _json_of(size), declared)
        assert r.status_code == status, (size, r.text)


@pytest.mark.asyncio
@pytest.mark.parametrize("declared", [True, False])
async def test_without_the_token_it_is_still_401_and_nothing_is_read(client, declared):  # noqa: F811
    r, taken = await _send(client.app, "/tasks", _json_of(2 * MAX_REQUEST_BYTES), declared,
                           headers={})

    assert r.status_code == 401, r.text
    assert taken == 0


@pytest.mark.asyncio
async def test_the_longest_fields_fit_with_every_character_escaped(client):  # noqa: F811
    wide = "\U0001F600"    # one character of a field, 12 bytes as JSON \u escapes
    for path, fields in (
            ("/tasks", {"task": wide * 20000, "repository": wide * 300, "branch": wide * 300}),
            ("/tasks/x/decision", {"action": "continue", "reason": wide * 4000,
                                   "message": wide * 8000, "notes": wide * 8000,
                                   "cursor": wide * 200})):
        r, _ = await _send(client.app, path, json.dumps(fields).encode(), declared=True)
        assert r.status_code not in (413, 422), (path, r.text)
