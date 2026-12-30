"""
A size limit for requests (api/request_size.py), applied while the body is
received. The voice upload keeps its own limit (test_voice_upload_size.py).
"""

from pathlib import Path

import httpx
import pytest
import yaml
from starlette.requests import ClientDisconnect, Request
from starlette.responses import PlainTextResponse

from api import request_size
from api.request_size import RequestSizeLimit

REPO = Path(__file__).resolve().parents[2]
MiB = 1024 * 1024
CHUNK = 64 * 1024
ROUTES = ["/loadouts", "/api/vectors/search"]


@pytest.fixture
def app(api, lm, monkeypatch):
    monkeypatch.setattr(request_size, "MAX_REQUEST_BYTES", MiB)
    return lm.main.app


def _json_of(size):
    """A JSON object of exactly `size` bytes."""
    head, tail = b'{"pad": "', b'"}'
    return head + b"a" * (size - len(head) - len(tail)) + tail


async def _send(app, path, body, declared=None, headers=()):
    """POST `body` in CHUNK pieces; the answer and how many pieces were taken."""
    taken = 0

    async def pieces():
        nonlocal taken
        for at in range(0, len(body), CHUNK):
            taken += 1
            yield body[at:at + CHUNK]

    sent = {"Content-Type": "application/json", **dict(headers)}
    if declared is not None:
        sent["Content-Length"] = str(declared)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post(path, content=pieces(), headers=sent)
    return r, taken


def _assert_refused(r):
    assert r.status_code == 413, r.text
    assert r.json() == {"detail": {"message": "Request too large (limit 1 MB)"}}


@pytest.mark.anyio
@pytest.mark.parametrize("path", ROUTES + ["/no/such/path"])
async def test_declared_length_over_the_limit_is_refused_before_reading(app, path):
    r, taken = await _send(app, path, _json_of(2 * MiB), declared=2 * MiB)

    _assert_refused(r)
    assert taken == 0


@pytest.mark.anyio
@pytest.mark.parametrize("path", ROUTES)
async def test_body_without_length_is_cut_off_at_the_limit(app, path):
    r, taken = await _send(app, path, _json_of(4 * MiB))

    _assert_refused(r)
    assert taken == MiB // CHUNK + 1    # the piece that passed the limit is the last


@pytest.mark.anyio
@pytest.mark.parametrize("declared", [True, False])
async def test_the_limit_itself_is_accepted_and_one_byte_more_is_not(app, declared):
    for size, status in ((MiB, 422), (MiB + 1, 413)):    # 422: read, and no loadout
        r, _ = await _send(app, "/loadouts", _json_of(size),
                           declared=size if declared else None)
        assert r.status_code == status, (size, r.text)


@pytest.mark.anyio
async def test_a_request_refused_for_another_reason_keeps_that_answer(app, monkeypatch):
    monkeypatch.setenv("LOADOUT_REQUIRE_AUTH", "true")

    r, taken = await _send(app, "/api/vectors/search", _json_of(2 * MiB), declared=2 * MiB)

    assert r.status_code == 401, r.text
    assert taken == 0


@pytest.mark.anyio
@pytest.mark.parametrize("declared", [2 * MiB, None])
async def test_the_413_has_the_cors_headers_of_other_errors(app, declared):
    headers = {"Origin": "http://localhost", "X-Requested-With": "test"}

    r, _ = await _send(app, "/api/vectors/search", _json_of(2 * MiB), declared, headers)

    _assert_refused(r)
    assert r.headers["access-control-allow-origin"] == "http://localhost"


@pytest.mark.anyio
async def test_the_voice_upload_keeps_its_own_limit(app, lm, monkeypatch):
    from api import voice
    lm.make_active("inference-4gpu")
    monkeypatch.setattr(voice, "MAX_UPLOAD_BYTES", 2 * MiB)
    over_own = b"z" * (3 * MiB)

    r, taken = await _send(app, "/api/voice/transcribe", over_own, declared=len(over_own),
                           headers={"Content-Type": "multipart/form-data; boundary=x"})

    assert r.status_code == 413 and "limit 2 MB" in r.text, r.text
    assert taken == 0
    # over the general limit, under its own: the form is read (and found wrong)
    body = b"z" * (MiB + CHUNK)
    r, _ = await _send(app, "/api/voice/transcribe", body, declared=len(body),
                       headers={"Content-Type": "multipart/form-data; boundary=x"})
    assert r.status_code != 413, r.text


def test_only_routes_with_a_limit_of_their_own_are_left_out(main_module):
    from api import voice
    own = {(method, "/api" + route.path) for route in voice.router.routes
           if isinstance(route, voice._UploadSizeRoute) for method in route.methods}

    assert request_size.OWN_LIMIT == own


# ── the middleware on its own ────────────────────────────────────────────────

async def _call(inner, chunks, scope=None):
    """Run RequestSizeLimit(inner) on `chunks`; (messages sent, chunks left)."""
    incoming = [{"type": "http.request", "body": c, "more_body": True} for c in chunks]
    sent = []

    async def receive():
        return incoming.pop(0) if incoming else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = scope or {"type": "http", "method": "POST", "path": "/x", "headers": []}
    await RequestSizeLimit(inner)(scope, receive, send)
    return sent, len(incoming)


def _statuses(sent):
    return [m["status"] for m in sent if m["type"] == "http.response.start"]


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(request_size, "MAX_REQUEST_BYTES", 10)


@pytest.mark.anyio
async def test_an_app_that_carries_on_after_the_cut_off_gets_one_413_and_no_more_body(small):
    seen = []

    async def inner(scope, receive, send):
        for _ in range(4):
            seen.append((await receive())["type"])
        await PlainTextResponse("read it all")(scope, receive, send)

    sent, left = await _call(inner, [b"123456"] * 4)

    assert _statuses(sent) == [413]
    assert len([m for m in sent if not m.get("more_body")]) == 2    # start and one body
    assert seen == ["http.request"] + ["http.disconnect"] * 3
    assert left == 2


@pytest.mark.anyio
@pytest.mark.parametrize("gives_up", [True, False])
async def test_an_answer_already_started_gets_no_second_one(small, gives_up):
    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        try:
            await Request(scope, receive).body()
        except ClientDisconnect:
            if gives_up:
                raise
        await send({"type": "http.response.body", "body": b"own end"})

    if gives_up:    # the server then closes the connection: not a whole answer
        with pytest.raises(ClientDisconnect):
            await _call(inner, [b"123456"] * 4)
    else:
        sent, _ = await _call(inner, [b"123456"] * 4)
        assert _statuses(sent) == [200]
        assert sent[-1]["body"] == b"own end"


@pytest.mark.anyio
async def test_a_client_that_leaves_and_an_error_of_the_app_pass_through(small):
    async def inner(scope, receive, send):
        await Request(scope, receive).body()

    with pytest.raises(ClientDisconnect):     # not turned into a 413
        await _call(inner, [b"1234"])

    async def broken(scope, receive, send):
        await receive()
        raise RuntimeError("own error")

    with pytest.raises(RuntimeError, match="own error"):
        await _call(broken, [b"1234"])


@pytest.mark.anyio
async def test_other_connections_are_left_alone(small):
    async def receive():
        return {}

    async def send(message):
        pass

    got = []

    async def inner(scope, receive_, send_):
        got.append((receive_, send_))

    await RequestSizeLimit(inner)({"type": "websocket", "path": "/ws"}, receive, send)

    assert got == [(receive, send)]


def test_compose_hands_the_settings_to_the_manager():
    doc = yaml.safe_load((REPO / "docker" / "compose.loadout.yml").read_text(encoding="utf-8"))
    env = dict(e.split("=", 1) for e in doc["services"]["loadout-manager"]["environment"])

    assert env["LOADOUT_MAX_REQUEST_MB"] == "${LOADOUT_MAX_REQUEST_MB:-}"
    assert env["VOICE_MAX_UPLOAD_MB"] == "${VOICE_MAX_UPLOAD_MB:-}"
