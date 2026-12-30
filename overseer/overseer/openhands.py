"""Thin async client for the OpenHands 0.59 REST API (the subset the overseer uses)."""

import asyncio
from typing import Any, Callable

import httpx

EVENT_PAGE = 100  # the events endpoint rejects larger limits
HEALTH_TIMEOUT = 3.0  # below the 5 s Docker healthcheck timeout of /health


class UnusableAnswer(httpx.HTTPError):
    """A successful answer from OpenHands that cannot be used: empty, not JSON, or not of
    the expected shape. The message says what is wrong and never holds the body."""

    def __init__(self, what: str):
        super().__init__(f"unusable answer from OpenHands: {what}")


def _expect(ok, what: str) -> None:
    if not ok:
        raise UnusableAnswer(what)


def _events(data) -> list[dict]:
    """The events of one page."""
    _expect(isinstance(data, dict) and isinstance(data.get("events"), list), "no list of events")
    for e in data["events"]:
        _expect(isinstance(e, dict) and type(e.get("id")) is int, "an event without an integer id")
        _expect(all(isinstance(e.get(k) or {}, dict) for k in ("args", "extras")), "an event of the wrong shape")
    return data["events"]


def _conversation_id(data) -> str:
    _expect(isinstance(data, dict) and isinstance(data.get("conversation_id"), str)
            and data["conversation_id"], "no conversation_id")
    return data["conversation_id"]


def _conversations(data) -> list[dict]:
    _expect(isinstance(data, dict) and isinstance(data.get("results"), list), "no list of conversations")
    for c in data["results"]:
        _conversation_id(c)
    return data["results"]


def _first_message(data) -> str | None:
    for e in _events(data):
        if e.get("source") == "user" and e.get("action") == "message":
            content = (e.get("args") or {}).get("content") or ""
            _expect(isinstance(content, str), "a message that is not text")
            return content
    return None


def _conversation(data) -> dict | None:
    _expect(data is None or isinstance(data, dict), "not a conversation")  # null: no such one
    return data


def _changes(data) -> list[dict] | None:
    if data is None:  # not a list, so not an empty one
        return None
    _expect(isinstance(data, list) and all(isinstance(c, dict) and isinstance(c.get("path", ""), str)
                                           for c in data), "no list of changed files")
    return data


def _diff(data) -> dict:
    sides = ("original", "modified")
    _expect(isinstance(data, dict) and any(k in data for k in sides)
            and all(isinstance(data.get(k) or "", str) for k in sides), "not a diff")
    return data


def _settings(data) -> dict:
    # They are posted back with changes, and restored after an escalation: not from just any object.
    _expect(isinstance(data, dict) and "llm_model" in data, "not the settings")
    return data


class OpenHands:
    def __init__(self, base_url: str, timeout: float = 30.0, transport=None,
                 retry_delays: tuple[float, ...] = (0.5, 2.0)):
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout, transport=transport)
        self._retry_delays = retry_delays

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _json(self, method: str, path: str, check: Callable[[Any], Any], **kw) -> Any:
        """One request whose answer is read; `check` returns what is wanted of it. GETs
        are retried on transport errors, 5xx and unusable answers (they change nothing);
        other methods are not, so nothing is done twice. What still fails is raised as
        httpx.HTTPError."""
        delays = self._retry_delays if method == "GET" else ()
        for attempt in range(len(delays) + 1):
            try:
                r = await self._http.request(method, path, **kw)
                r.raise_for_status()
                try:
                    data = r.json()
                except ValueError:
                    raise UnusableAnswer("not JSON" if r.content else "empty body") from None
                return check(data)
            except httpx.HTTPError as e:
                transient = isinstance(e, (httpx.TransportError, UnusableAnswer)) or (
                    isinstance(e, httpx.HTTPStatusError) and e.response.status_code >= 500)
                if not transient or attempt == len(delays):
                    raise
                await asyncio.sleep(delays[attempt])

    async def _send(self, path: str, **kw) -> None:
        """A POST whose answer is not needed: a successful status says OpenHands has done
        it, whatever follows, so it is never sent again for what follows."""
        async with self._http.stream("POST", path, **kw) as r:
            r.raise_for_status()
            try:
                await r.aread()  # keeps the connection
            except httpx.HTTPError:
                pass

    async def health(self) -> bool:
        r = await self._http.get("/health", timeout=HEALTH_TIMEOUT)
        return r.status_code == 200

    async def create_conversation(self, message: str, instructions: str | None = None,
                                  repository: str | None = None, branch: str | None = None) -> str:
        body = {"initial_user_msg": message, "conversation_instructions": instructions,
                "repository": repository, "selected_branch": branch}
        return await self._json("POST", "/api/conversations", _conversation_id,
                                json={k: v for k, v in body.items() if v is not None})

    async def conversations(self) -> list[dict]:
        """The newest conversations (id, status, ...), newest first."""
        return await self._json("GET", "/api/conversations", _conversations, params={"limit": EVENT_PAGE})

    async def first_message(self, cid: str) -> str | None:
        """The message a conversation was started with; None while it has none."""
        return await self._json("GET", f"/api/conversations/{cid}/events", _first_message,
                                params={"start_id": 0, "limit": EVENT_PAGE})

    async def conversation(self, cid: str) -> dict | None:
        return await self._json("GET", f"/api/conversations/{cid}", _conversation)

    async def events_since(self, cid: str, after_id: int) -> list[dict]:
        """Every event with id > after_id, oldest first."""
        out: list[dict] = []
        start = after_id + 1

        def page(data):
            batch = _events(data)
            more = bool(data.get("has_more"))
            # Else the same page would be asked for again and again.
            _expect(not more or (batch and batch[-1]["id"] >= start),
                    "an events page that says more follows but does not move on")
            return batch, more

        while True:
            batch, more = await self._json("GET", f"/api/conversations/{cid}/events", page,
                                           params={"start_id": start, "limit": EVENT_PAGE})
            out.extend(batch)
            if not more:
                return out
            start = batch[-1]["id"] + 1

    async def send_message(self, cid: str, text: str) -> None:
        await self._send(f"/api/conversations/{cid}/message", json={"message": text})

    async def stop(self, cid: str) -> None:
        await self._send(f"/api/conversations/{cid}/stop")

    async def pause(self, cid: str) -> None:
        """The agent takes no further step once the one it is in is done; the conversation
        and its files stay. A message makes it go on (setting the state back to running
        does not, in 0.59)."""
        await self._send(f"/api/conversations/{cid}/events",
                         json={"action": "change_agent_state", "args": {"agent_state": "paused"}})

    async def git_changes(self, cid: str) -> list[dict] | None:
        """None: OpenHands answers with an error, so what changed is not known. 0.59 answers
        404 when its git command fails; a workspace without a git repository gives an empty
        list."""
        try:
            return await self._json("GET", f"/api/conversations/{cid}/git/changes", _changes)
        except httpx.HTTPStatusError:
            return None

    async def git_diff(self, cid: str, path: str) -> dict:
        return await self._json("GET", f"/api/conversations/{cid}/git/diff", _diff, params={"path": path})

    async def settings(self) -> dict:
        return await self._json("GET", "/api/settings", _settings)

    async def save_settings(self, changes: dict) -> None:
        """Merge `changes` into the saved settings. Fields OpenHands reports but
        does not accept back are dropped; leaving llm_api_key out keeps the
        stored key."""
        current = await self.settings()
        drop = {"llm_api_key_set", "search_api_key_set", "provider_tokens_set",
                "secrets_store", "email", "email_verified", "llm_api_key"}
        body = {k: v for k, v in current.items() if v is not None and k not in drop}
        body.update(changes)
        await self._send("/api/settings", json=body)
