"""Alert docs point to the right page and warn before /stop.

- The activity feed is on the Dashboard (ui/src/pages/Dashboard.jsx), not on
  the Monitor page; no doc or Help page may say otherwise.
- The GPU heat steps in the troubleshooting runbook offer stopping only the hot
  card's service before /stop, and warn that /stop ends a training run.
"""
import re
from pathlib import Path

MANAGER = Path(__file__).resolve().parents[1]
REPO = MANAGER.parent
PAGES = REPO / "ui" / "src" / "pages"
HELP = REPO / "ui" / "src" / "components" / "help"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_activity_feed_is_rendered_on_the_dashboard_only():
    users = sorted(p.name for p in PAGES.glob("*.jsx") if "<ActivityFeed" in _read(p))
    assert users == ["Dashboard.jsx"]


def _docs():
    yield from (REPO / "docs").rglob("*.md")
    yield from HELP.rglob("*.jsx")


# "activity feed on the Monitor page", "the Monitor page activity feed",
# "Monitor → Activity" and the like.
_MONITOR_FEED = re.compile(
    r"activity feed (?:on|in|of|under) the Monitor"
    r"|Monitor(?: page)?(?:'s|&apos;s)? activity feed"
    r"|Monitor (?:→|->|&rarr;) Activity",
    re.IGNORECASE)


def test_no_doc_puts_the_activity_feed_on_the_monitor_page():
    wrong = []
    for path in _docs():
        text = re.sub(r"\s+", " ", _read(path))
        for m in _MONITOR_FEED.finditer(text):
            wrong.append(f"{path.relative_to(REPO)}: {m.group(0)[:120]}")
    assert not wrong, "\n".join(wrong)


def _heat_section() -> str:
    text = _read(REPO / "docs" / "troubleshooting-runbook.md")
    start = text.index("### GPU Temperature Issues")
    end = text.index("\n---", start)
    return text[start:end]


def test_heat_steps_stop_one_service_before_the_whole_loadout():
    section = _heat_section()
    one = section.index("/api/services/<service>/stop")
    everything = section.index("curl -X POST http://localhost:8800/stop")
    assert one < everything


def test_heat_steps_warn_that_stop_ends_a_training_run():
    section = _heat_section()
    everything = section.index("curl -X POST http://localhost:8800/stop")
    warning = section.rfind("**Warning:**", 0, everything)
    assert warning != -1, "no warning before the /stop call"
    assert "training run" in re.sub(r"[>\s]+", " ", section[warning:everything]).lower()
