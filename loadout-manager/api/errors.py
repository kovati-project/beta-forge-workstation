"""One body shape for every error response (#289, #361).

Every 4xx/5xx answer of this API has the body

    {"detail": {"message": "<readable text>", "errors": [...]}}

``message`` is always present and is fixed text chosen by the route (never a
path or an exception's text, #364/#367). ``errors`` is present only when there
is a list of individual problems: request validation (422) and the routes that
validate a document (custom loadouts, Alertmanager routing). A few routes add
their own fields next to ``message`` so a client can branch on them without
parsing text: ``GET /api/admin/status`` (``authentik``, ``url``) and
``GET /api/voice/status`` (``whisper``, ``piper``). The 409 for "already
running" (``busy``: a held service claim or stack lock, or a profile switch,
stop, secret rotation or other recreate in the way) carries ``code: "busy"``.
The 409 for an unfinished docker/.env write (envfile.EnvPendingError, whatever
raised it) carries ``code: "env_write_pending"``, the ``copies`` (name, size,
time, same_as_env; never contents) and the ``command`` that says how to fix it.
A change that may have been made all the same (no answer from the service that
makes it, or its 5xx) carries ``outcome_unknown: true``: the admin user routes
and ``DELETE /api/vectors/collections/{name}``.

Route code keeps raising ``HTTPException(status, "text")`` (or a dict with
``message``); the handlers installed here turn every form into the shape above,
so no call site has to build it. Responses built outside the exception
handlers (the access middleware) use ``error_response``.

``unavailable(message)`` is the 503 a route raises when the thing it reports on
cannot be read (Authentik, Langfuse, Prometheus, Docker). These routes used to
answer 200 ``{"available": false, "reason": ...}``.
``read_env_or_503(path)`` is that 503 for docker/.env (no permission, not
UTF-8, an I/O error), with the same fixed text on every route that reads it.
"""

import errno
import logging
from http import HTTPStatus
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .envfile import (ENV_UNREADABLE, PENDING_COMMAND, EnvPendingError, EnvUncheckedError,
                      EnvUnreadableError, read_env, refuse_pending)

logger = logging.getLogger(__name__)

INTERNAL_ERROR_MESSAGE = "Internal server error; see the loadout-manager log"
# For a message that already says what was not done.
DISK_FULL_ADVICE = "The disk is full; free some space and try again"
# "may not": what a request did before the write that failed is not known here.
DISK_FULL_MESSAGE = ("The disk is full, so the request failed and its changes may not have "
                     "been saved; free some space and try again")
VALIDATION_MESSAGE = "Invalid request"
# Of each validation error only these keys are returned: pydantic v2 also gives
# `input` (the submitted value, which can be a password or token) and `ctx`.
_VALIDATION_KEYS = ("loc", "msg", "type")
# 503 message when the Docker daemon cannot be queried. Docker's own error can
# name the socket path, so it goes to the log, not the response (#364).
DOCKER_UNAVAILABLE = "Docker cannot be queried; see the loadout-manager log"


def _phrase(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "Error"


def _validation_text(errors: List[Any]) -> str:
    """'field: message; ...' for pydantic/FastAPI validation errors, the text
    the UI used to build from FastAPI's raw error list."""
    parts = []
    for item in errors:
        if isinstance(item, Mapping) and item.get("msg"):
            loc = item.get("loc")
            where = ".".join(str(p) for p in loc if p not in ("body", "query")) \
                if isinstance(loc, (list, tuple)) else ""
            parts.append(f"{where}: {item['msg']}" if where else str(item["msg"]))
        elif isinstance(item, str):
            parts.append(item)
    return "; ".join(parts)


def error_body(message: str, errors: Optional[List[Any]] = None, **extra: Any) -> Dict[str, Any]:
    """The ``detail`` object: ``{"message": ..., "errors": [...]?, **extra}``."""
    body: Dict[str, Any] = {"message": message}
    if errors is not None:
        body["errors"] = list(errors)
    body.update(extra)
    return body


def normalize_detail(detail: Any, status: int) -> Dict[str, Any]:
    """Any ``HTTPException.detail`` as the ``detail`` object."""
    if isinstance(detail, str):
        return {"message": detail or _phrase(status)}
    if isinstance(detail, Mapping):
        body = dict(detail)
        message = body.get("message")
        if not isinstance(message, str) or not message:
            errors = body.get("errors")
            message = _validation_text(errors) if isinstance(errors, list) else ""
            body["message"] = message or _phrase(status)
        if "errors" in body and not isinstance(body["errors"], list):
            body["errors"] = [body["errors"]]
        return body
    if isinstance(detail, (list, tuple)):
        items = [{k: e[k] for k in _VALIDATION_KEYS if k in e}
                 if isinstance(e, Mapping) and "msg" in e else e for e in detail]
        return {"message": _validation_text(items) or _phrase(status), "errors": items}
    if detail is None:
        return {"message": _phrase(status)}
    return {"message": str(detail)}


def error_response(status: int, message: str, errors: Optional[List[Any]] = None,
                   headers: Optional[Dict[str, str]] = None, **extra: Any) -> JSONResponse:
    """A JSONResponse with the error body, for code outside the exception handlers."""
    return JSONResponse(status_code=status,
                        content=jsonable_encoder({"detail": error_body(message, errors, **extra)}),
                        headers=headers)


def busy(message: str) -> HTTPException:
    """409 for an action refused because one is already running. The ``code``
    lets the UI tell it from other refusals without reading the text."""
    return HTTPException(status_code=409, detail=error_body(message, code="busy"))


def env_pending_state(e: EnvPendingError) -> Dict[str, Any]:
    """An unfinished docker/.env write as the API reports it (a refusal, /status)."""
    return {"message": str(e), "copies": [c._asdict() for c in e.copies],
            "command": PENDING_COMMAND}


def env_write_pending(e: EnvPendingError) -> HTTPException:
    """409 for what is refused while a write of docker/.env is unfinished."""
    return HTTPException(status_code=409, detail=error_body(
        code="env_write_pending", **env_pending_state(e)))


def unavailable(message: str, **extra: Any) -> HTTPException:
    """503 for 'the source this route reads cannot be reached or queried'.
    ``raise errors.unavailable("Prometheus timed out")``."""
    return HTTPException(status_code=503, detail=error_body(message, **extra))


def env_unreadable(path: Path, error: Exception) -> HTTPException:
    """The 503 for a docker/.env that cannot be read (``error``: the OSError or
    UnicodeError of reading it), or EnvPendingError (a 409) when an unfinished
    write is why. Only the type is logged: the text of a UnicodeDecodeError
    quotes bytes of the file, and an OSError's can name the path."""
    logger.error("Cannot read docker/.env (%s)", type(error).__name__)
    try:
        refuse_pending(path)
    except EnvUncheckedError:   # its directory cannot be read either: the same 503
        pass
    return unavailable(ENV_UNREADABLE)


def read_env_or_503(path: Path) -> Dict[str, str]:
    """envfile.read_env(path), or the 503 of env_unreadable when it cannot be read."""
    try:
        return read_env(path)
    except (OSError, UnicodeError) as e:
        raise env_unreadable(path, e) from None


async def _http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code,
                        content=jsonable_encoder({"detail": normalize_detail(exc.detail, exc.status_code)}),
                        headers=getattr(exc, "headers", None))


async def _env_pending(request: Request, exc: EnvPendingError) -> JSONResponse:
    return await _http_exception(request, env_write_pending(exc))


async def _env_unchecked(request: Request, exc: EnvUncheckedError) -> JSONResponse:
    return await _http_exception(request, unavailable(str(exc)))


async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = jsonable_encoder([{k: e[k] for k in _VALIDATION_KEYS if k in e}
                               for e in exc.errors()])
    return JSONResponse(status_code=422, content={"detail": {
        "message": _validation_text(errors) or VALIDATION_MESSAGE,
        "errors": errors,
    }})


def disk_full(exc: BaseException) -> bool:
    """A write refused for lack of space or quota."""
    return isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT)


async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
    # The traceback is logged by the server; the body stays fixed text.
    logger.error("Unhandled error on %s %s: %s", request.method, request.url.path,
                 type(exc).__name__)
    message = DISK_FULL_MESSAGE if disk_full(exc) else INTERNAL_ERROR_MESSAGE
    return JSONResponse(status_code=500, content={"detail": {"message": message}})


def install(app: FastAPI) -> None:
    """Register the handlers that give every error response the one shape."""
    app.add_exception_handler(StarletteHTTPException, _http_exception)
    app.add_exception_handler(EnvPendingError, _env_pending)
    app.add_exception_handler(EnvUncheckedError, _env_unchecked)
    app.add_exception_handler(EnvUnreadableError, _env_unchecked)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(Exception, _unhandled)
