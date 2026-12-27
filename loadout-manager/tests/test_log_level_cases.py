"""The level of a log line, as GET /api/operations/logs gives it, for the lines
in ui/tests/logLevelCases.json. The UI's log viewer reads levels with the same
rule (ui/src/utils/logLevel.js) and is checked against the same file
(ui/tests/logLevel.test.mjs), so the two cannot drift apart: "no errors" or
"error_count=0" is not an error line in either."""

import json
from pathlib import Path

import pytest
from linear_time import SHRINK, assert_linear, built

CASES_FILE = Path(__file__).resolve().parents[2] / "ui" / "tests" / "logLevelCases.json"
CASES = json.loads(CASES_FILE.read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("line,level", CASES, ids=[repr(c[0])[:60] for c in CASES])
def test_level_of_a_log_line(line, level):
    from api import operations

    entries = operations._parse_logs(line.encode(), redact=lambda message: message)
    # An empty line is skipped by _parse_logs; its level is that of no text.
    got = entries[0]["level"] if entries else operations._log_level(line)
    assert got == level


# Long lines that nearly match each pattern; a line can be 1 MB.
LONG = 1_000_000
LONG_LINES = {
    "json keys": ("{", ('"level" ', LONG // 8)),
    "json spaces": ('{"level":', (" ", LONG), "x"),
    "json starts": ("{", ('"lvl":"', LONG // 7)),
    "level=": (("?level= level= ", LONG // 15),),
    "brackets": (("[error] 1#", LONG // 10),),
    "nginx digits": ("[error] ", ("1", LONG), "#x"),
    "redis": ("1:M 1 Dec 2026 ", ("0.:", LONG // 3), "x"),
    "name": (("A", LONG), " x"),
    "dotted name": (("a.", LONG // 2), "x"),
    "errors": (("Error", LONG // 5), "x"),
    "underscores": (("_", LONG), "x"),
    "worker": ("(", ("a", LONG), " pid=x"),
    "thread": ("thread '", ("a", LONG)),
}


@pytest.mark.parametrize("name", LONG_LINES)
def test_a_long_line_is_read_in_linear_time(name):
    from api import operations

    parts = LONG_LINES[name]
    assert_linear(operations._log_level, built(parts), built(parts, SHRINK), name)
