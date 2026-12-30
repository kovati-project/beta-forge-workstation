"""Work that ends when the client that asked for it has gone.

uvicorn does not end a handler when the connection closes. Without this, a search or a
model's turn goes on to the end for an answer that nobody gets.
"""

import asyncio
import logging
from typing import Awaitable, Dict

from fastapi import Request

logger = logging.getLogger(__name__)


class CallerLeft(Exception):
    """The caller disconnected before the answer was ready."""


async def _gone(request: Request) -> None:
    """Returns once the caller has disconnected. The body has been read by then."""
    try:
        while (await request.receive())["type"] != "http.disconnect":
            pass
    except Exception as e:      # says nothing about the caller: never give up on it
        logger.warning("%s: cannot watch for a disconnect: %s", request.url.path, type(e).__name__)
        await asyncio.get_running_loop().create_future()


async def unless_gone(request: Request, work: Awaitable[Dict]) -> Dict:
    """The result of ``work``. CallerLeft once the caller has gone: ``work`` is then
    cancelled at its next await, which also closes the request it was waiting for."""
    answer = asyncio.ensure_future(work)
    gone = asyncio.ensure_future(_gone(request))
    try:
        await asyncio.wait((answer, gone), return_when=asyncio.FIRST_COMPLETED)
        if not answer.done():
            raise CallerLeft()
        return answer.result()
    finally:
        gone.cancel()
        answer.cancel()     # if already done, this only keeps asyncio from logging it
        await asyncio.wait((answer, gone))
