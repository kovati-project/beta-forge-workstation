"""The secrets of the UI's mock API (ui/tools/mock-api/data.js) are real ones:
same services, same reason not to rotate as config.MANAGED_SECRETS."""

import re
from pathlib import Path

from config import GENERATED_SECRETS, MANAGED_SECRETS

DATA = (Path(__file__).resolve().parents[2] / "ui" / "tools" / "mock-api" / "data.js").read_text(encoding="utf-8")
ROW = re.compile(r"\{ key: '(\w+)', last_rotated: .*? affects: \[(.*?)\], "
                 r"rotatable: (true|false), note: (?:null|'(.*?)') \}")


def test_listed_secrets_match_the_config():
    body = re.search(r"export const secrets = .*?\n\}\);", DATA, re.S).group(0)
    rows = ROW.findall(body)
    assert len(rows) == body.count("key:") > 1
    for key, affects, rotatable, note in rows:
        spec = MANAGED_SECRETS[key]
        assert re.findall(r"'([^']+)'", affects) == [svc for _, svc in spec["recreate"]], key
        assert (rotatable == "true") == (spec["rotate"] is None), key
        assert note == (spec["rotate"] or ""), key


def test_generated_secrets_are_generated_ones():
    body = re.search(r"export const setupSecrets = .*?\n\}\);", DATA, re.S).group(0)
    names = set(re.findall(r"\b[A-Z][A-Z0-9_]{4,}\b", body))
    assert names and names <= set(GENERATED_SECRETS)
