"""
GET /api/traces against Langfuse (FR-19, #31).

httpx.AsyncClient is swapped for one on a MockTransport, so nothing leaves the
process. Not proven here: that a real Langfuse accepts the keys, or that
loadout-manager reaches http://langfuse:3000 over the ai-workstation network
(host check).
"""

import base64
import json
from pathlib import Path

import httpx
import pytest
import yaml


@pytest.fixture
def lf(api, monkeypatch):
    from api import traces
    seen = []
    state = {"handler": lambda request: httpx.Response(200, json={"data": []})}
    real = httpx.AsyncClient

    def handler(request):
        seen.append(request)
        return state["handler"](request)

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(*args, **kwargs)

    monkeypatch.setattr(traces, "LANGFUSE_URL", "http://langfuse.test:3000")
    monkeypatch.setattr(traces, "LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setattr(traces, "LANGFUSE_SECRET_KEY", "sk-test")
    monkeypatch.setattr(traces.httpx, "AsyncClient", factory)

    class L:
        pass
    o = L()
    o.seen, o.state, o.traces, o.monkeypatch = seen, state, traces, monkeypatch
    return o


@pytest.mark.parametrize("pub,sec", [("", ""), ("pk-test", ""), ("", "sk-test")])
def test_missing_keys_is_unavailable_with_reason_and_no_request(api, lf, pub, sec):
    lf.monkeypatch.setattr(lf.traces, "LANGFUSE_PUBLIC_KEY", pub)
    lf.monkeypatch.setattr(lf.traces, "LANGFUSE_SECRET_KEY", sec)

    r = api.client.get("/api/traces")

    assert r.status_code == 503, r.text      # #289: was 200 {"available": false}
    assert "LANGFUSE_PUBLIC_KEY" in r.json()["detail"]["message"]
    assert lf.seen == []  # no bare 401 round trip


def test_langfuse_unreachable_is_unavailable_with_reason(api, lf):
    def boom(request):
        raise httpx.ConnectError("All connection attempts failed")
    lf.state["handler"] = boom

    r = api.client.get("/api/traces")

    assert r.status_code == 503, r.text
    assert "unreachable" in r.json()["detail"]["message"]


def test_langfuse_401_is_unavailable_not_a_bare_401(api, lf):
    lf.state["handler"] = lambda request: httpx.Response(401, json={"message": "no"})

    r = api.client.get("/api/traces")

    assert r.status_code == 503, r.text
    assert "rejected" in r.json()["detail"]["message"]


@pytest.mark.parametrize("status,reason", [
    (503, "Langfuse returned HTTP 503; it may still be starting"),
    (429, "Langfuse is busy (HTTP 429); try again in a moment"),
    (404, "Langfuse returned HTTP 404; check its address (LOADOUT_LANGFUSE_URL)"),
    (302, "Langfuse returned HTTP 302; check its address (LOADOUT_LANGFUSE_URL)"),
    (500, "Langfuse returned HTTP 500"),
])
def test_another_status_is_named_with_what_to_do(api, lf, status, reason):
    lf.state["handler"] = lambda request: httpx.Response(status, text="secret")

    r = api.client.get("/api/traces")

    assert (r.status_code, r.json()) == (503, {"detail": {"message": reason}})


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ConnectTimeout])
def test_a_langfuse_that_is_not_there_is_not_said_to_time_out(api, lf, error):
    def gone(request):
        raise error("no route")
    lf.state["handler"] = gone
    assert (api.client.get("/api/traces").json()["detail"]["message"]
            == "Langfuse is unreachable; check that the langfuse container is running")


def _timed_out(api):
    r = api.client.get("/api/traces")
    assert r.status_code == 503, r.text
    message = r.json()["detail"]["message"]
    assert message.startswith("Langfuse timed out") and "unreachable" not in message


def test_a_langfuse_that_hangs_is_not_called_unreachable(api, lf):
    def hang(request):
        raise httpx.ReadTimeout("slow")
    lf.state["handler"] = hang
    _timed_out(api)


def test_an_answer_that_trickles_in_is_cut_off(api, lf):
    import asyncio
    import time

    class Trickle(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(200):
                await asyncio.sleep(0.05)
                yield b" "
    lf.monkeypatch.setattr(lf.traces, "_ANSWER_SECONDS", 0.3)
    lf.state["handler"] = lambda request: httpx.Response(200, stream=Trickle())
    began = time.monotonic()
    _timed_out(api)
    assert time.monotonic() - began < 5         # 10 s without the limit


def test_success_sends_basic_auth_and_filters(api, lf):
    lf.state["handler"] = lambda request: httpx.Response(200, json={
        "data": [
            {"id": "a", "latency": 1.0},
            {"id": "b", "latency": 6.0},
        ],
        "meta": {"totalItems": 2},
    })

    r = api.client.get("/api/traces", params={"name": "chat", "min_latency": 2})

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is True
    assert [t["id"] for t in body["traces"]] == ["b"]
    assert body["total"] == 1                     # of the matches, not of all traces
    (req,) = lf.seen
    assert req.url.host == "langfuse.test" and req.url.path == "/api/public/traces"
    assert req.url.params["name"] == "chat"
    assert body["filters"] == {"name": "chat", "min_latency": 2.0}
    expected = "Basic " + base64.b64encode(b"pk-test:sk-test").decode()
    assert req.headers["authorization"] == expected


def test_compose_passes_keys_and_in_network_url():
    repo = Path(__file__).resolve().parents[2]
    env = yaml.safe_load((repo / "docker/compose.loadout.yml").read_text())[
        "services"]["loadout-manager"]["environment"]
    assert "LOADOUT_LANGFUSE_URL=http://langfuse:3000" in env
    assert "LANGFUSE_PUBLIC_KEY=${LANGFUSE_PUBLIC_KEY:-}" in env
    assert "LANGFUSE_SECRET_KEY=${LANGFUSE_SECRET_KEY:-}" in env
    example = (repo / "docker/.env.example").read_text().splitlines()
    assert "LANGFUSE_PUBLIC_KEY=" in example and "LANGFUSE_SECRET_KEY=" in example


# ── keys saved through the Settings page apply live ─────────────────────────

def test_keys_saved_in_env_file_take_effect_without_restart(api, lf):
    lf.monkeypatch.setattr(lf.traces, "LANGFUSE_PUBLIC_KEY", "")
    lf.monkeypatch.setattr(lf.traces, "LANGFUSE_SECRET_KEY", "")
    assert api.client.get("/api/traces").status_code == 503

    r = api.client.patch("/api/config/LANGFUSE_PUBLIC_KEY", json={"value": "pk-live"})
    assert r.status_code == 200
    r = api.client.patch("/api/config/LANGFUSE_SECRET_KEY", json={"value": "sk-live"})
    assert r.status_code == 200

    body = api.client.get("/api/traces").json()
    assert body["available"] is True
    (req,) = lf.seen
    assert req.headers["authorization"] == "Basic " + base64.b64encode(b"pk-live:sk-live").decode()


def test_env_file_value_wins_and_clearing_it_disables_traces(api, lf):
    api.env_file.write_text("LANGFUSE_PUBLIC_KEY=pk-file\nLANGFUSE_SECRET_KEY=sk-file\n")
    api.client.get("/api/traces")
    assert lf.seen[-1].headers["authorization"] == \
        "Basic " + base64.b64encode(b"pk-file:sk-file").decode()

    api.env_file.write_text("LANGFUSE_PUBLIC_KEY=\nLANGFUSE_SECRET_KEY=sk-file\n")
    assert api.client.get("/api/traces").status_code == 503 and len(lf.seen) == 1


def test_start_up_environment_is_the_fallback(api, lf):
    # docker/.env has no Langfuse keys: the container environment (pk-test/sk-test) is used
    api.env_file.write_text("KOVATI_OS_MODE=workstation\n")
    assert api.client.get("/api/traces").json()["available"] is True
    assert lf.seen[-1].headers["authorization"] == \
        "Basic " + base64.b64encode(b"pk-test:sk-test").decode()


# ── filters: the name is Langfuse's, model and status are none of its ────────

def test_the_name_is_sent_to_langfuse_which_pages_and_counts(api, lf):
    api.client.get("/api/traces", params={"name": "RAG answer "})

    (req,) = lf.seen
    assert req.url.params["name"] == "RAG answer "     # as typed: Langfuse matches it exactly
    assert req.url.params["page"] == "1"


def test_the_name_is_sent_with_every_page_of_a_latency_scan(api, lf):
    lf.state["handler"] = _paged(_rows(150))

    _get(api, name="chat", min_latency=5)

    assert [r.url.params["name"] for r in lf.seen] == ["chat", "chat"]


@pytest.mark.parametrize("params", [
    {"model": "m1"}, {"status": "error"}, {"model": "m1", "name": "chat"},
], ids=["model", "status", "model and name"])
def test_model_and_status_are_refused_not_ignored(api, lf, params):
    r = api.client.get("/api/traces", params=params)

    assert r.status_code == 400, r.text
    message = r.json()["detail"]["message"]
    assert "model and status" in message and "name=" in message
    assert lf.seen == []


def test_the_old_filters_are_refused_without_langfuse_keys_too(api, lf):
    lf.monkeypatch.setattr(lf.traces, "LANGFUSE_PUBLIC_KEY", "")

    assert api.client.get("/api/traces", params={"model": "m1"}).status_code == 400


def test_empty_filters_ask_for_nothing(api, lf):
    # A panel loaded before the name filter sends model= with every request.
    body = _get(api, model="", status="", name="")

    (req,) = lf.seen
    assert not {"model", "status", "name"} & set(req.url.params)
    assert body["available"] is True


# ── dates: what Langfuse's datetime takes, else a 400 before any request ─────

@pytest.mark.parametrize("value", [
    "2026-06-01T00:00:00Z",
    "2026-06-01T12:30:00+02:00",
    "2026-06-01T12:30:00-0500",
    "2026-06-01T12:30:00.5Z",
    "2026-06-01T12:30:00.123456789+02:00",
    "2028-02-29T23:59:59Z",
], ids=["Z", "offset", "offset without colon", "fraction", "fraction and offset",
        "leap day"])
def test_a_date_and_time_with_offset_reaches_langfuse_unchanged(api, lf, value):
    _get(api, start_date=value, end_date=value)

    (req,) = lf.seen
    assert (req.url.params["fromTimestamp"], req.url.params["toTimestamp"]) == (value, value)


@pytest.mark.parametrize("field", ["start_date", "end_date"])
@pytest.mark.parametrize("value", [
    "2026-06-01",
    "2026-06-01T00:00:00",
    "2026-06-01T00:00Z",
    "2026-06-01 00:00:00Z",
    "2026-06-01t00:00:00z",
    "2026-06-01T00:00:00 02:00",        # a + that was not written as %2B
    "2026-06-01T00:00:00Z\n",
    "2026-02-30T00:00:00Z",
    "2026-06-01T24:00:00Z",
    "2026-06-01T12:30:00+05",
    "yesterday",
], ids=["plain date", "no offset", "no seconds", "a space", "lower case", "bare plus",
        "a newline", "no such day", "hour 24", "offset of hours only", "a word"])
def test_a_date_langfuse_would_refuse_is_a_400_and_not_sent(api, lf, field, value):
    r = api.client.get("/api/traces", params={field: value})

    assert r.status_code == 400, r.text
    message = r.json()["detail"]["message"]
    assert message.startswith(f"{field} must be a full date and time with an offset")
    assert "2026-06-01T00:00:00Z" in message
    assert lf.seen == []


def test_a_wrong_date_is_refused_without_langfuse_keys_too(api, lf):
    lf.monkeypatch.setattr(lf.traces, "LANGFUSE_PUBLIC_KEY", "")

    assert api.client.get("/api/traces", params={"start_date": "2026-06-01"}).status_code == 400


def test_an_empty_date_is_no_filter(api, lf):
    _get(api, start_date="", end_date="")

    (req,) = lf.seen
    assert not {"fromTimestamp", "toTimestamp"} & set(req.url.params)


# ── latency is filtered here: across Langfuse's pages, not within one ────────

def _paged(rows, meta=True):
    """A fake Langfuse that pages `rows` by its page and limit parameters. Like
    the real one it refuses a limit above 100."""
    def handler(request):
        page, limit = int(request.url.params["page"]), int(request.url.params["limit"])
        if limit > 100:
            return httpx.Response(400, json={"message": "Invalid request data"})
        body = {"data": rows[(page - 1) * limit:page * limit]}
        if meta:
            body["meta"] = {"page": page, "limit": limit, "totalItems": len(rows),
                            "totalPages": -(-len(rows) // limit)}
        return httpx.Response(200, json=body)
    return handler


def _rows(n, slow=()):
    return [{"id": f"t{i}", "latency": 9.0 if i in slow else 1.0} for i in range(n)]


def _get(api, **params):
    r = api.client.get("/api/traces", params=params)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("meta", [True, False], ids=["meta", "no meta"])
def test_matches_on_a_later_langfuse_page_are_found_and_counted(api, lf, meta):
    lf.state["handler"] = _paged(_rows(250, slow={120, 210}), meta)

    body = _get(api, min_latency=5, limit=10)

    assert [t["id"] for t in body["traces"]] == ["t120", "t210"]
    assert body["count"] == 2 and body["total"] == 2
    assert body["total_is_lower_bound"] is False
    assert [r.url.params["page"] for r in lf.seen] == ["1", "2", "3"]


def test_page_counts_filtered_traces(api, lf):
    lf.state["handler"] = _paged(_rows(300, slow={1, 101, 102, 201, 202}))

    body = _get(api, min_latency=5, limit=2, page=2)

    assert [t["id"] for t in body["traces"]] == ["t102", "t201"]
    assert body["page"] == 2 and body["total"] == 5
    assert body["total_is_lower_bound"] is False


def test_the_scan_stops_once_the_page_is_full_and_says_so(api, lf):
    lf.state["handler"] = _paged(_rows(500, slow=set(range(500))))

    body = _get(api, min_latency=5, limit=50)

    assert body["count"] == 50 and body["total"] == 100
    assert body["total_is_lower_bound"] is True
    assert len(lf.seen) == 1


def test_the_scan_is_bounded(api, lf):
    size, pages = lf.traces.SCAN_PAGE_SIZE, lf.traces.MAX_SCAN_PAGES
    lf.state["handler"] = _paged(_rows(size * pages + 1, slow={size * pages}))

    body = _get(api, min_latency=5)

    assert body["traces"] == [] and body["total"] == 0
    assert body["total_is_lower_bound"] is True
    assert len(lf.seen) == pages


def test_a_trace_that_moved_to_the_next_page_is_counted_once(api, lf):
    # A new trace arriving during the scan shifts the older ones down by one.
    def handler(request):
        rows = _rows(150, slow={99})
        if request.url.params["page"] == "1":
            return httpx.Response(200, json={"data": rows[:100], "meta": {"totalPages": 2}})
        return httpx.Response(200, json={"data": rows[99:], "meta": {"totalPages": 2}})
    lf.state["handler"] = handler

    body = _get(api, min_latency=5)

    assert [t["id"] for t in body["traces"]] == ["t99"] and body["total"] == 1


# ── a limit above Langfuse's 100 ─────────────────────────────────────────────

def _sent(lf):
    return [(int(r.url.params["page"]), int(r.url.params["limit"])) for r in lf.seen]


@pytest.mark.parametrize("limit,page,first,last,asked", [
    (101, 1, 0, 101, [1, 2]),
    (250, 1, 0, 250, [1, 2, 3]),
    (150, 2, 150, 300, [2, 3]),           # starts in the middle of Langfuse's page 2
    (180, 2, 180, 360, [2, 3, 4]),        # from the middle, over three of them
    (500, 2, 500, 620, [6, 7]),           # the last, short page
], ids=["101", "250", "from the middle", "three pages", "the end"])
def test_a_limit_above_100_is_read_in_pages_of_100(api, lf, limit, page, first, last, asked):
    lf.state["handler"] = _paged(_rows(620))

    body = _get(api, limit=limit, page=page, name="chat")

    assert [t["id"] for t in body["traces"]] == [f"t{i}" for i in range(first, last)]
    assert body["count"] == last - first
    assert body["total"] == 620 and body["total_is_lower_bound"] is False   # Langfuse's
    assert _sent(lf) == [(n, 100) for n in asked]
    assert {r.url.params["name"] for r in lf.seen} == {"chat"}


def test_a_large_page_past_the_scan_bound_is_still_read(api, lf):
    lf.state["handler"] = _paged(_rows(2600))

    body = _get(api, limit=500, page=5)

    assert [t["id"] for t in body["traces"]] == [f"t{i}" for i in range(2000, 2500)]
    assert body["total"] == 2600 and body["total_is_lower_bound"] is False
    assert _sent(lf) == [(n, 100) for n in range(21, 26)]


def test_a_large_page_after_the_last_is_empty_with_the_true_total(api, lf):
    lf.state["handler"] = _paged(_rows(150))

    body = _get(api, limit=200, page=3)

    assert body["traces"] == [] and body["total"] == 150
    assert body["total_is_lower_bound"] is False


def test_a_large_page_does_not_invent_a_total(api, lf):
    lf.state["handler"] = _paged(_rows(250), meta=False)

    body = _get(api, limit=200)

    assert body["count"] == 200 and body["total"] is None


@pytest.mark.parametrize("limit", [1, 100])
def test_a_limit_up_to_100_is_one_request_as_asked(api, lf, limit):
    lf.state["handler"] = _paged(_rows(250))

    assert _get(api, limit=limit, page=2)["count"] == limit

    assert _sent(lf) == [(2, limit)]


def test_a_large_limit_with_a_latency_filter_asks_100_at_a_time(api, lf):
    lf.state["handler"] = _paged(_rows(250, slow={10, 210}))

    body = _get(api, limit=500, min_latency=5)

    assert [t["id"] for t in body["traces"]] == ["t10", "t210"] and body["total"] == 2
    assert _sent(lf) == [(1, 100), (2, 100), (3, 100)]


def test_an_error_on_a_later_page_is_not_a_partial_answer(api, lf):
    first = _paged(_rows(250))
    lf.state["handler"] = lambda request: (
        first(request) if request.url.params["page"] == "1" else httpx.Response(500))

    assert api.client.get("/api/traces", params={"min_latency": 5}).status_code == 503


@pytest.mark.parametrize("params", [{}, {"min_latency": 0, "name": ""}], ids=["none", "UI default"])
def test_without_a_local_filter_langfuse_pages_and_counts(api, lf, params):
    lf.state["handler"] = _paged(_rows(250))

    body = _get(api, limit=10, page=3, **params)

    assert body["total"] == 250 and body["total_is_lower_bound"] is False
    assert [t["id"] for t in body["traces"]] == [f"t{i}" for i in range(20, 30)]
    (req,) = lf.seen
    assert (req.url.params["page"], req.url.params["limit"]) == ("3", "10")


def _pages(lf, *pages):
    """Serve these lists of traces as Langfuse's pages."""
    def handler(request):
        number = int(request.url.params["page"])
        return httpx.Response(200, json={"data": pages[number - 1],
                                         "meta": {"totalPages": len(pages)}})
    lf.state["handler"] = handler


def test_a_trace_seen_on_the_page_before_does_not_end_the_next_page(api, lf):
    """A trace logged during the scan pushes older ones to the next page."""
    a, b, c = ({"id": i, "latency": 2} for i in "abc")
    _pages(lf, [a, b], [b, c])
    body = api.client.get("/api/traces?min_latency=1").json()
    assert [t["id"] for t in body["traces"]] == ["a", "b", "c"]


def test_the_latency_bounds_include_the_value_itself(api, lf):
    _pages(lf, [{"id": str(n), "latency": n} for n in (1, 2, 3)])
    body = api.client.get("/api/traces?min_latency=2&max_latency=2").json()
    assert [t["id"] for t in body["traces"]] == ["2"]


# ── a scan that stopped at its bound says how far it searched (T1) ──────────

@pytest.mark.parametrize("slow,total", [({3000}, 0), ({5, 1500, 2500}, 2)],
                         ids=["no match", "a few matches"])
def test_a_scan_stopped_by_its_bound_says_how_many_traces_it_searched(api, lf, slow, total):
    lf.state["handler"] = _paged(_rows(5000, slow=slow))

    body = _get(api, min_latency=5, limit=50)

    assert body["total"] == total and body["count"] == total
    assert body["total_is_lower_bound"] is True
    searched = lf.traces.SCAN_PAGE_SIZE * lf.traces.MAX_SCAN_PAGES
    assert body["searched_only_newest"] == searched


@pytest.mark.parametrize("rows,params", [
    (_rows(500, slow=set(range(500))), {"min_latency": 5}),    # stopped: page full
    (_rows(250, slow={120}), {"min_latency": 5}),               # Langfuse had no more
    (_rows(5000), {}),                                          # no latency filter
], ids=["page full", "all searched", "no scan"])
def test_a_scan_that_did_not_reach_its_bound_names_no_limit(api, lf, rows, params):
    lf.state["handler"] = _paged(rows)

    body = _get(api, limit=50, **params)

    assert body["searched_only_newest"] is None


def test_a_trace_read_twice_is_not_counted_twice_as_searched(api, lf):
    size, pages = lf.traces.SCAN_PAGE_SIZE, lf.traces.MAX_SCAN_PAGES
    rows = _rows(size * pages * 2)

    def handler(request):       # one new trace arrives between two pages
        start = (int(request.url.params["page"]) - 1) * (size - 1)
        return httpx.Response(200, json={"data": rows[start:start + size],
                                         "meta": {"totalPages": 2 * pages}})
    lf.state["handler"] = handler

    body = _get(api, min_latency=5)

    assert len(lf.seen) == pages
    assert body["searched_only_newest"] == size * pages - (pages - 1)


# ── the search stops when the caller has gone (T2) ──────────────────────────

def test_the_scan_stops_when_the_caller_disconnects(api, lf):
    import asyncio

    HANG = 30
    asked = asyncio.Event()
    disconnect = asyncio.Event()
    cancelled = []

    async def handler(request):       # lf's handler counts it in lf.seen
        asked.set()
        try:
            await asyncio.sleep(0.2)            # a slow Langfuse
        except asyncio.CancelledError:
            cancelled.append(request.url.params["page"])
            raise
        page = int(request.url.params["page"])
        rows = _rows(5000)[(page - 1) * 100:page * 100]
        return httpx.Response(200, json={"data": rows, "meta": {"totalPages": 50}})

    lf.state["handler"] = handler

    query = b"min_latency=5"
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": "GET", "scheme": "http", "path": "/api/traces",
             "raw_path": b"/api/traces", "query_string": query,
             "headers": [(b"host", b"t")], "client": ("c", 1), "server": ("t", 80)}
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        pass

    async def run():
        task = asyncio.ensure_future(api.client.app(scope, receive, send))
        await asyncio.wait_for(asked.wait(), HANG)
        disconnect.set()                        # the caller leaves during page 1
        await asyncio.wait_for(task, HANG)

    asyncio.run(run())

    # Without the stop: all 20 pages, read one after the other.
    assert len(lf.seen) == 1
    assert cancelled == ["1"]                   # the read it was waiting for ends too


def test_a_caller_who_is_still_there_is_not_cancelled(api, lf):
    import asyncio

    HANG = 30
    heard = asyncio.Event()     # the watch has had a message and asks again
    calls = 0

    async def handler(request):       # a slow Langfuse
        await asyncio.wait_for(heard.wait(), HANG)
        return httpx.Response(200, json={"data": _rows(3, slow={1}), "meta": {"totalPages": 1}})

    lf.state["handler"] = handler
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": "GET", "scheme": "http", "path": "/api/traces",
             "raw_path": b"/api/traces", "query_string": b"min_latency=5",
             "headers": [(b"host", b"t")], "client": ("c", 1), "server": ("t", 80)}
    sent = []

    async def receive():
        nonlocal calls
        calls += 1
        if calls == 1:          # the GET's empty body: a message, but no goodbye
            return {"type": "http.request", "body": b"", "more_body": False}
        heard.set()
        await asyncio.get_running_loop().create_future()

    async def send(message):
        sent.append(message)

    asyncio.run(asyncio.wait_for(api.client.app(scope, receive, send), HANG))

    assert sent[0]["status"] == 200
    body = json.loads(b"".join(m.get("body", b"") for m in sent[1:]))
    assert [t["id"] for t in body["traces"]] == ["t1"]


# ── one trace nested too deeply does not take the others down (T5) ──────────

def _nested(depth):
    value = "deep"
    for _ in range(depth):
        value = [value]
    return value


@pytest.mark.parametrize("depth", [98, 1000, 100_000])
def test_a_deeply_nested_field_is_replaced_and_the_other_traces_are_answered(api, lf, depth):
    from api.json_depth import MAX_DEPTH
    rows = [{"id": f"t{i}", "latency": 1.0, "input": f"question {i}"} for i in range(50)]
    rows[9]["input"] = _nested(MAX_DEPTH)          # deep, but not too deep
    rows[7].update(input="DEEP", output="answer 7")
    # Written by hand: json.dumps of 100000 levels fails like the parse does.
    text = json.dumps({"data": rows}).replace(
        '"DEEP"', "[" * depth + '"deep"' + "]" * depth)
    lf.state["handler"] = lambda request: httpx.Response(
        200, content=text.encode(), headers={"content-type": "application/json"})

    body = _get(api)

    assert [t["id"] for t in body["traces"]] == [f"t{i}" for i in range(50)]
    deep = body["traces"][7]
    assert deep["input"] == lf.traces.DEEP_FIELD
    assert "nested more than" in deep["input"]
    assert deep["output"] == "answer 7"             # the rest of that trace stays
    assert body["traces"][8]["input"] == "question 8"
    assert body["traces"][9]["input"] == _nested(MAX_DEPTH)


def test_brackets_in_strings_do_not_count_as_nesting():
    from api import traces
    text = json.dumps({"data": [{"id": "a", "input": "[[[{{ \\\" ]]", "x": [[1]]}]})

    assert json.loads(traces._cut_deep(text, 4)) == {
        "data": [{"id": "a", "input": "[[[{{ \\\" ]]", "x": [None]}]}
    # Cut off inside a string: what follows the quote is still text.
    assert traces._cut_deep('["[[[[[[', 4) == '["[[[[[['
