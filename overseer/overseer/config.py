"""Settings, read once from the environment (docker/compose.codegen.yml)."""

import os
from dataclasses import dataclass


def _int(name: str, default: int, least: int = 1) -> int:
    raw = os.environ.get(name) or str(default)
    try:
        value = int(raw)
    except ValueError:
        value = least - 1
    if value < least:
        raise SystemExit(f"{name} must be a whole number of at least {least}, not {raw!r}")
    return value


@dataclass(frozen=True)
class Config:
    api_token: str
    db_path: str
    openhands_url: str

    # Who reviews runs. "external": nobody here; the overseer flags runs that
    # need a review and an operator (or Claude Code) decides through the API.
    # "bedrock": Claude on Amazon Bedrock (bedrock-mantle, Messages API).
    supervisor: str
    aws_region: str
    supervisor_model: str
    supervisor_fallback_model: str
    supervisor_effort: str

    # Escalation: the LiteLLM model string OpenHands switches to when the
    # supervisor escalates, e.g. "bedrock/anthropic.claude-opus-5-5". Empty
    # disables escalation; `python -m overseer doctor` checks the ID first.
    escalation_llm_model: str
    # What OpenHands' saved API key is restored to after an escalated
    # conversation has started (vLLM ignores it; it must just be non-empty).
    local_llm_api_key: str

    # Loop timing and hard limits (enforced in code, not by the model)
    poll_seconds: int
    review_seconds: int
    idle_review_seconds: int
    max_runtime_minutes: int
    max_reviews: int
    max_steers: int
    max_escalations: int
    digest_chars: int
    # When the reviewing model cannot be asked (bedrock only)
    max_unreviewed_minutes: int  # after this long without a review, the agent is paused
    max_pause_minutes: int       # after this long paused, the task is stopped

    @classmethod
    def from_env(cls) -> "Config":
        token = os.environ.get("OVERSEER_API_TOKEN", "")
        if len(token) < 24:
            raise SystemExit("OVERSEER_API_TOKEN must be set (at least 24 characters)")
        supervisor = os.environ.get("SUPERVISOR", "external")
        if supervisor not in ("external", "bedrock"):
            raise SystemExit("SUPERVISOR must be 'external' or 'bedrock'")
        return cls(
            api_token=token,
            supervisor=supervisor,
            db_path=os.environ.get("OVERSEER_DB", "/data/overseer/overseer.db"),
            openhands_url=os.environ.get("OPENHANDS_URL", "http://openhands:3000").rstrip("/"),
            aws_region=os.environ.get("AWS_REGION", "us-east-1"),
            supervisor_model=os.environ.get("SUPERVISOR_MODEL", "anthropic.claude-opus-5-5"),
            supervisor_fallback_model=os.environ.get("SUPERVISOR_FALLBACK_MODEL", "anthropic.claude-opus-4-8"),
            supervisor_effort=os.environ.get("SUPERVISOR_EFFORT", "medium"),
            # Escalation needs Bedrock credentials, so only the bedrock supervisor uses it.
            escalation_llm_model=os.environ.get("ESCALATION_LLM_MODEL", "") if supervisor == "bedrock" else "",
            local_llm_api_key=os.environ.get("LOCAL_LLM_API_KEY", "local-llm"),
            poll_seconds=_int("POLL_SECONDS", 15),
            review_seconds=_int("REVIEW_SECONDS", 180),
            idle_review_seconds=_int("IDLE_REVIEW_SECONDS", 600),
            max_runtime_minutes=_int("MAX_RUNTIME_MINUTES", 120),
            max_reviews=_int("MAX_REVIEWS", 40),
            max_steers=_int("MAX_STEERS", 8, 0),
            max_escalations=_int("MAX_ESCALATIONS", 1, 0),
            digest_chars=_int("DIGEST_CHARS", 24000),
            max_unreviewed_minutes=_int("MAX_UNREVIEWED_MINUTES", 15),
            max_pause_minutes=_int("MAX_PAUSE_MINUTES", 45),
        )
