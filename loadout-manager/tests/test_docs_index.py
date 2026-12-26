"""docs/README.md is the index of docs/: no page is left out, no link is dead.

Required: every docs/runbooks/*.md and every other docs/*.md. Only inline links
are read; web addresses and #sections of the index itself are not checked.
"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DOCS = REPO / "docs"
INDEX = DOCS / "README.md"

LINK = re.compile(r"\]\(([^()\s]+)\)")


def _linked():
    """Link target as written (without its #section) -> the path it means."""
    targets = (t.split("#")[0] for t in LINK.findall(INDEX.read_text(encoding="utf-8")))
    return {t: (DOCS / t).resolve() for t in targets if t and "://" not in t}


def test_every_page_is_in_the_index():
    pages = [p for p in (*DOCS.glob("*.md"), *DOCS.glob("runbooks/*.md")) if p != INDEX]
    linked = set(_linked().values())
    missing = sorted(p.relative_to(REPO).as_posix() for p in pages if p not in linked)
    assert not missing, f"not linked from docs/README.md: {', '.join(missing)}"


def test_every_link_in_the_index_exists():
    dead = sorted(target for target, path in _linked().items() if not path.exists())
    assert not dead, f"docs/README.md links what does not exist: {', '.join(dead)}"
