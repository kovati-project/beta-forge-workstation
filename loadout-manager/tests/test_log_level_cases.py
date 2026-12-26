"""The level of a log line, as GET /api/operations/logs gives it, for the lines
in ui/tests/logLevelCases.json. The UI's log viewer reads levels with the same
rule (ui/src/utils/logLevel.js) and is checked against the same file
(ui/tests/logLevel.test.mjs), so the two cannot drift apart: "no errors" or
"error_count=0" is not an error line in either."""

import json
from pathlib import Path

import pytest

CASES_FILE = Path(__file__).resolve().parents[2] / "ui" / "tests" / "logLevelCases.json"
CASES = json.loads(CASES_FILE.read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("line,level", CASES, ids=[repr(c[0])[:60] for c in CASES])
def test_level_of_a_log_line(line, level):
    from api import operations

    entries = operations._parse_logs(line.encode(), redact=lambda message: message)
    # An empty line is skipped by _parse_logs; its level is that of no text.
    got = entries[0]["level"] if entries else operations._log_level(line)
    assert got == level
