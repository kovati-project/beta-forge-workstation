"""HTTP API. Every route but /health needs `Authorization: Bearer <OVERSEER_API_TOKEN>`."""

import asyncio
import hashlib
import hmac
import logging
import sqlite3
from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .digest import redact, redact_repr
from .runner import Overseer, StaleDecision, TaskPaused

HEALTH_TIMEOUT = 3.0  # seconds for the OpenHands check; the Docker healthcheck gives /health 5
# A size limit for requests. The longest fields below, with every character written
# as a JSON \u escape, come to about a quarter of this.
MAX_REQUEST_BYTES = 1024 * 1024

log = logging.getLogger("overseer")


def _digest(value: str) -> bytes:
    # Hash first: compare_digest then sees equal-length bytes, whatever the
    # header holds (it raises TypeError on non-ASCII str), and timing reveals
    # neither the token nor its length. Same as docker/mcp/common/bearer_auth.py.
    return hashlib.sha256(value.encode("utf-8", "surrogateescape")).digest()


def _redacted(value):
    """A stored record as it is sent out: every text in it redacted."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: _redacted(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redacted(v) for v in value]
    return value


class RequestSizeLimit:
    """Answers 413 to a request over MAX_REQUEST_BYTES, while it is being received:
    at once for a larger Content-Length, otherwise where the body passes the limit
    (FastAPI lets an HTTPException from reading the body through)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit, received = MAX_REQUEST_BYTES, 0
        refusal = f"request too large (limit {limit} bytes)"
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            await JSONResponse({"detail": refusal}, status_code=413)(scope, receive, send)
            return

        async def counted():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(413, refusal)
            return message

        await self.app(scope, counted, send)


class NewTask(BaseModel):
    task: str = Field(min_length=10, max_length=20000)
    repository: str | None = Field(None, max_length=300)
    branch: str | None = Field(None, max_length=300)


class Note(BaseModel):
    text: str = Field(min_length=1, max_length=8000)


class Verdict(BaseModel):
    """A decision from an external supervisor (escalation is Bedrock-only)."""
    action: Literal["continue", "steer", "stop", "done"]
    reason: str = Field(min_length=1, max_length=4000)
    message: str = Field("", max_length=8000)  # to the agent; required for steer
    notes: str = Field("", max_length=8000)    # replaces the running notes; empty keeps them
    # The `cursor` of the digest this decision is based on. Only `stop` works without it:
    # otherwise the decision would also cover what the agent did since.
    cursor: str | None = Field(None, max_length=200)


def create_app(build_overseer) -> FastAPI:
    """`build_overseer()` returns (Overseer, api_token); it runs at startup."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        ov, token = build_overseer()
        app.state.ov, app.state.expected = ov, _digest(f"Bearer {token}")
        await ov.resume()
        yield
        await ov.shutdown()
        await ov.oh.aclose()

    # No /docs, /redoc or /openapi.json: they would answer without the token.
    app = FastAPI(title="OpenHands overseer", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(httpx.HTTPError)
    async def openhands_error(request: Request, exc: httpx.HTTPError):
        return JSONResponse({"detail": f"OpenHands request failed: {redact_repr(exc)}"}, status_code=502)

    @app.exception_handler(sqlite3.OperationalError)
    async def database_error(request: Request, exc: sqlite3.OperationalError):
        log.error("the database cannot be used: %s", exc)  # disk full, locked, read-only
        return JSONResponse({"detail": "the overseer's database cannot be read or written at the moment"},
                            status_code=503)

    @app.exception_handler(StaleDecision)
    @app.exception_handler(TaskPaused)
    async def conflict(request: Request, exc: Exception):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    # Added first, so inside check_token: a request without the token is not read.
    app.add_middleware(RequestSizeLimit)

    @app.middleware("http")
    async def check_token(request: Request, call_next):
        # Here and not in a dependency: FastAPI reads the whole body before those.
        if request.url.path != "/health":
            header = request.headers.get("authorization", "")
            if not hmac.compare_digest(_digest(header), request.app.state.expected):
                return JSONResponse({"detail": "missing or wrong bearer token"}, status_code=401)
        return await call_next(request)

    def overseer(request: Request) -> Overseer:
        return request.app.state.ov

    @app.get("/health")
    async def health(request: Request):
        ov: Overseer = request.app.state.ov
        check = asyncio.create_task(asyncio.wait_for(ov.oh.health(), HEALTH_TIMEOUT))
        # Under way first, so that a wait for a locked database (problems) falls within its time.
        await asyncio.sleep(0)
        problems = ov.problems()
        try:
            openhands = await check
        except Exception:  # noqa: BLE001
            openhands = False
        return {"ok": True, "openhands": openhands, "problems": problems,
                "active_tasks": sum(1 for r in ov.runs.values() if r.handle and not r.handle.done())}

    @app.post("/tasks", status_code=201)
    async def submit(body: NewTask, ov: Overseer = Depends(overseer)):
        return {"id": ov.submit(body.task, body.repository, body.branch)}

    @app.get("/tasks")
    async def list_tasks(limit: int = 50, ov: Overseer = Depends(overseer)):
        def rows():  # whole tasks are read and masked: off the event loop
            tasks = _redacted(ov.store.tasks(min(max(limit, 1), 200)))
            return [{**t, "task": t["task"][:120]} for t in tasks]  # cut only once redacted

        return await asyncio.to_thread(rows)

    @app.get("/tasks/{tid}")
    async def show(tid: str, ov: Overseer = Depends(overseer)):
        t = ov.store.task(tid)
        if not t:
            raise HTTPException(404, "no such task")
        t["decisions"] = ov.store.decisions(tid)
        report = t.pop("report")  # redacted when it was written; a second pass could only change its diffs
        t.pop("delivery")  # the loop's own record; what it holds is among the decisions
        return {**_redacted(t), "report": report}

    @app.post("/tasks/{tid}/stop")
    async def stop(tid: str, ov: Overseer = Depends(overseer)):
        # A run of this process is stopped also while the database cannot be read.
        if tid not in ov.runs and not ov.store.task(tid):
            raise HTTPException(404, "no such task")
        return {"stopping": await ov.stop_task(tid)}

    @app.post("/tasks/{tid}/message")
    async def message(tid: str, body: Note, ov: Overseer = Depends(overseer)):
        if not await ov.message(tid, body.text):
            raise HTTPException(409, "task is not running")
        return {"sent": True}

    @app.get("/tasks/{tid}/digest")
    async def digest(tid: str, wait: int = 0, ov: Overseer = Depends(overseer)):
        """Activity since the last decision. `wait` (seconds, up to 300) blocks
        until a review is due or the run ends."""
        d = await ov.digest(tid, min(max(wait, 0), 300))
        if d is None:
            raise HTTPException(404, "no such task")
        return d

    @app.post("/tasks/{tid}/decision")
    async def decide(tid: str, body: Verdict, ov: Overseer = Depends(overseer)):
        if body.action == "steer" and not body.message.strip():
            raise HTTPException(422, "steer needs a message")
        if not ov.store.task(tid):
            raise HTTPException(404, "no such task")
        ended = await ov.decide(tid, body.action, body.reason, body.message, body.notes, body.cursor)
        if ended is None:
            raise HTTPException(409, "task is not running")
        return {"applied": body.action, "ended": ended}

    return app
