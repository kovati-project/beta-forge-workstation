"""Thin async client for the OpenHands 0.59 REST API (the subset the overseer uses)."""

from typing import Any

import httpx

EVENT_PAGE = 100  # the events endpoint rejects larger limits


class OpenHands:
    def __init__(self, base_url: str, timeout: float = 30.0):
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _json(self, method: str, path: str, **kw) -> Any:
        r = await self._http.request(method, path, **kw)
        r.raise_for_status()
        return r.json() if r.content else None

    async def health(self) -> bool:
        r = await self._http.get("/health")
        return r.status_code == 200

    async def create_conversation(self, message: str, instructions: str | None = None,
                                  repository: str | None = None, branch: str | None = None) -> str:
        body = {"initial_user_msg": message, "conversation_instructions": instructions,
                "repository": repository, "selected_branch": branch}
        data = await self._json("POST", "/api/conversations",
                                json={k: v for k, v in body.items() if v is not None})
        return data["conversation_id"]

    async def conversation(self, cid: str) -> dict | None:
        return await self._json("GET", f"/api/conversations/{cid}")

    async def events_since(self, cid: str, after_id: int) -> list[dict]:
        """Every event with id > after_id, oldest first."""
        out: list[dict] = []
        start = after_id + 1
        while True:
            data = await self._json("GET", f"/api/conversations/{cid}/events",
                                    params={"start_id": start, "limit": EVENT_PAGE})
            batch = data.get("events", [])
            out.extend(batch)
            if not data.get("has_more") or not batch:
                return out
            start = batch[-1]["id"] + 1

    async def send_message(self, cid: str, text: str) -> None:
        await self._json("POST", f"/api/conversations/{cid}/message", json={"message": text})

    async def stop(self, cid: str) -> None:
        await self._json("POST", f"/api/conversations/{cid}/stop")

    async def git_changes(self, cid: str) -> list[dict]:
        try:
            return await self._json("GET", f"/api/conversations/{cid}/git/changes") or []
        except httpx.HTTPStatusError:
            return []  # no git repository in the workspace

    async def git_diff(self, cid: str, path: str) -> dict:
        return await self._json("GET", f"/api/conversations/{cid}/git/diff", params={"path": path})

    async def settings(self) -> dict:
        return await self._json("GET", "/api/settings")

    async def save_settings(self, changes: dict) -> None:
        """Merge `changes` into the saved settings. Fields OpenHands reports but
        does not accept back are dropped; leaving llm_api_key out keeps the
        stored key."""
        current = await self.settings()
        drop = {"llm_api_key_set", "search_api_key_set", "provider_tokens_set",
                "secrets_store", "email", "email_verified", "llm_api_key"}
        body = {k: v for k, v in current.items() if v is not None and k not in drop}
        body.update(changes)
        await self._json("POST", "/api/settings", json=body)
