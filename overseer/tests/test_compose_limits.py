"""docker/compose.codegen.yml passes the limits from docker/.env with the code's defaults."""

import re
from pathlib import Path

from overseer.config import Config

COMPOSE = Path(__file__).resolve().parents[2] / "docker" / "compose.codegen.yml"
LIMITS = ("MAX_RUNTIME_MINUTES", "MAX_STEERS", "MAX_REVIEWS", "MAX_ESCALATIONS",
          "REVIEW_SECONDS", "IDLE_REVIEW_SECONDS", "POLL_SECONDS",
          "MAX_UNREVIEWED_MINUTES", "MAX_PAUSE_MINUTES")


def test_compose_defaults_match_the_code(monkeypatch):
    monkeypatch.setenv("OVERSEER_API_TOKEN", "t" * 24)
    for name in LIMITS:
        monkeypatch.delenv(name, raising=False)
    cfg = Config.from_env()
    text = COMPOSE.read_text(encoding="utf-8")
    for name in LIMITS:
        found = re.findall(rf"^      - {name}=\$\{{OVERSEER_{name}:-(\d+)\}}$", text, re.M)
        assert found == [str(getattr(cfg, name.lower()))], name
