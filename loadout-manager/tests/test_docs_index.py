"""docs/README.md is the index of docs/: no page is left out, no link is dead.

Required: every markdown page under docs/ that git tracks, so that a local draft
does not fail the run. The reports in docs/validation/ are covered by a link to
their folder. Only inline links are read; web addresses and #sections of the index
itself are not checked.
"""

import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DOCS = REPO / "docs"
INDEX = DOCS / "README.md"
# Folders that one link in the index covers.
WHOLE_FOLDERS = (DOCS / "validation",)

LINK = re.compile(r"""\]\(\s*<?([^()\s<>]+)>?(?:\s+(?:"[^"]*"|'[^']*'))?\s*\)""")


def _pages():
    """The markdown pages under docs/: those in git, or all of them without git."""
    try:
        listed = subprocess.run(["git", "ls-files", "-z", "docs"], cwd=REPO, check=True,
                                capture_output=True, text=True).stdout
        paths = [REPO / name for name in listed.split("\0") if name]
    except (OSError, subprocess.CalledProcessError):
        paths = list(DOCS.rglob("*"))
    return [p for p in paths if p.suffix == ".md" and p != INDEX]


def _linked():
    """Link target as written (without its #section) -> the path it means."""
    targets = (t.split("#")[0] for t in LINK.findall(INDEX.read_text(encoding="utf-8")))
    return {t: (DOCS / t).resolve() for t in targets if t and "://" not in t}


def test_every_page_is_in_the_index():
    linked = set(_linked().values())
    covered = linked.intersection(WHOLE_FOLDERS)
    missing = sorted(p.relative_to(REPO).as_posix() for p in _pages()
                     if p not in linked and p.parent not in covered)
    assert not missing, f"not linked from docs/README.md: {', '.join(missing)}"


def test_every_link_in_the_index_exists():
    dead = sorted(target for target, path in _linked().items() if not path.exists())
    assert not dead, f"docs/README.md links what does not exist: {', '.join(dead)}"
