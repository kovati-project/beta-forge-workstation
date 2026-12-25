#!/usr/bin/env python3
"""Tests for scripts/convert_labelstudio_to_alpaca.py on small export fixtures.

Standard library only; run via scripts/tests/test-convert-labelstudio.sh.
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "convert_labelstudio_to_alpaca.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "labelstudio"
failures = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global failures
    failures += not ok
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": {detail}"))


def run(fixture: str, out: Path, *extra: str):
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(FIXTURES / fixture), str(out), *extra],
        capture_output=True, text=True)


def records(out: Path) -> list:
    return [json.loads(line) for line in out.read_text().splitlines()]


with tempfile.TemporaryDirectory() as tmp:
    out = Path(tmp) / "train.jsonl"

    r = run("annotated.json", out)
    expected = [
        {"instruction": "Summarise this document.", "input": "A long text.", "output": "A short text."},
        {"instruction": "Name a colour.", "input": "", "output": "Blue."},
    ]
    check("annotated export converts", r.returncode == 0 and records(out) == expected, r.stderr)
    check("no skip summary when nothing is skipped", "skipped" not in r.stdout, r.stdout)

    r = run("annotated.json", out, "--default-instruction", "Unused.")
    check("own instruction wins over --default-instruction",
          r.returncode == 0 and records(out) == expected, r.stderr)

    r = run("unannotated.json", out)
    check("unannotated and cancelled tasks are skipped",
          r.returncode == 0 and records(out) == [
              {"instruction": "Redone after a skip.", "input": "", "output": "Second try."}],
          r.stderr)
    check("summary counts the skipped tasks",
          "1 unannotated, 1 cancelled, 1 no textarea text" in r.stdout, r.stdout)

    r = run("captioning.json", out, "--default-instruction", "Describe this image.")
    check("captioning export converts with --default-instruction",
          r.returncode == 0 and records(out) == [
              {"instruction": "Describe this image.", "input": "", "output": "A cat on a chair."}],
          r.stderr)

    out.write_text("previous dataset\n")
    r = run("captioning.json", out)
    check("0 records exits 1", r.returncode == 1, str(r.returncode))
    check("0 records names the flag",
          "0 records from 2 tasks" in r.stderr and "--default-instruction" in r.stderr, r.stderr)
    check("0 records leaves the output file alone", out.read_text() == "previous dataset\n")

sys.exit(1 if failures else 0)
