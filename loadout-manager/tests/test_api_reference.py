"""docs/api-reference.md lists every route of the app, with its access level."""
import re
from pathlib import Path

import main
from api import access

DOC = Path(__file__).resolve().parents[2] / "docs" / "api-reference.md"
ROW = re.compile(r"^\| (GET|POST|PUT|PATCH|DELETE) \| `([^`]+)` \| (open|signed in|admin) \|", re.M)


def _level(method, path):
    sample = re.sub(r"\{[^}]*\}", "x", path)
    if not access.is_protected(method, sample):
        return "open"
    return "admin" if access.requires_admin(method, sample) else "signed in"


def test_reference_matches_the_app():
    documented = {(m, p): level for m, p, level in ROW.findall(DOC.read_text(encoding="utf-8"))}
    actual = {(m.upper(), p): _level(m.upper(), p)
              for p, ops in main.app.openapi()["paths"].items() for m in ops}
    assert documented == actual
