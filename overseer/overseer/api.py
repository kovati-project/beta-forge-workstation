"""HTTP API. Every route but /health needs `Authorization: Bearer <OVERSEER_API_TOKEN>`."""

import asyncio
import hashlib
import hmac
from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .runner import Overseer

HEALTH_TIMEOUT = 3.0  # seconds for the OpenHands check; the Docker healthcheck gives /health 5


def _digest(value: str) -> bytes:
    # Hash first: compare_digest then sees equal-length bytes, whatever the
    # header holds (it raises TypeError on non-ASCII str), and timing reveals
    # neither the token nor its length. Same as docker/mcp/common/bearer_auth.py.
    return hashlib.sha256(value.encode("utf-8", "surrogateescape")).digest()


class NewTask(BaseModel):
    task: str = Field(min_length=10, max_length=20000)
    repository: str | None = None
    branch: str | None = None


class Note(BaseModel):
    text: str = Field(min_length=1, max_length=8000)


class Verdict(BaseModel):
    """A decision from an external supervisor (escalation is Bedrock-only)."""
    action: Literal["continue", "steer", "stop", "done"]
    reason: str = Field(min_length=1, max_length=4000)
    message: str = Field("", max_length=8000)  # to the agent; required for steer
    notes: str = Field("", max_length=8000)    # replaces the running notes; empty keeps them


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
        return JSONResponse({"detail": f"OpenHands request failed: {exc!r}"}, status_code=502)

    def auth(request: Request) -> Overseer:
        header = request.headers.get("authorization", "")
        if not hmac.compare_digest(_digest(header), request.app.state.expected):
            raise HTTPException(401, "missing or wrong bearer token")
        return request.app.state.ov

    @app.get("/health")
    async def health(request: Request):
        ov: Overseer = request.app.state.ov
        try:
            openhands = await asyncio.wait_for(ov.oh.health(), HEALTH_TIMEOUT)
        except Exception:  # noqa: BLE001
            openhands = False
        return {"ok": True, "openhands": openhands,
                "active_tasks": sum(1 for r in ov.runs.values() if r.handle and not r.handle.done())}

    @app.post("/tasks", status_code=201)
    async def submit(body: NewTask, ov: Overseer = Depends(auth)):
        return {"id": ov.submit(body.task, body.repository, body.branch)}

    @app.get("/tasks")
    async def list_tasks(limit: int = 50, ov: Overseer = Depends(auth)):
        return ov.store.tasks(min(max(limit, 1), 200))

    @app.get("/tasks/{tid}")
    async def show(tid: str, ov: Overseer = Depends(auth)):
        t = ov.store.task(tid)
        if not t:
            raise HTTPException(404, "no such task")
        t["decisions"] = ov.store.decisions(tid)
        return t

    @app.post("/tasks/{tid}/stop")
    async def stop(tid: str, ov: Overseer = Depends(auth)):
        if not ov.store.task(tid):
            raise HTTPException(404, "no such task")
        return {"stopping": await ov.stop_task(tid)}

    @app.post("/tasks/{tid}/message")
    async def message(tid: str, body: Note, ov: Overseer = Depends(auth)):
        if not await ov.message(tid, body.text):
            raise HTTPException(409, "task is not running")
        return {"sent": True}

    @app.get("/tasks/{tid}/digest")
    async def digest(tid: str, wait: int = 0, ov: Overseer = Depends(auth)):
        """Activity since the last decision. `wait` (seconds, up to 300) blocks
        until a review is due or the run ends."""
        d = await ov.digest(tid, min(max(wait, 0), 300))
        if d is None:
            raise HTTPException(404, "no such task")
        return d

    @app.post("/tasks/{tid}/decision")
    async def decide(tid: str, body: Verdict, ov: Overseer = Depends(auth)):
        if body.action == "steer" and not body.message.strip():
            raise HTTPException(422, "steer needs a message")
        if not ov.store.task(tid):
            raise HTTPException(404, "no such task")
        ended = await ov.decide(tid, body.action, body.reason, body.message, body.notes)
        if ended is None:
            raise HTTPException(409, "task is not running")
        return {"applied": body.action, "ended": ended}

    return app
