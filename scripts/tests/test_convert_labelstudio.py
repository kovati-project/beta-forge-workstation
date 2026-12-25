#!/usr/bin/env python3
"""Tests for scripts/convert_labelstudio_to_alpaca.py on small export fixtures.

Standard library only; run via scripts/tests/test-convert-labelstudio.sh.
"""

import importlib.util
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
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

    r = run("unannotated.json", out)
    check("success replaces an existing file", r.returncode == 0 and len(records(out)) == 1,
          r.stderr)

    r = run("two-annotations.json", out)
    check("first submitted annotation with text wins",
          r.returncode == 0 and records(out) == [
              {"instruction": "First was empty.", "input": "", "output": "From the second."},
              {"instruction": "Both have text.", "input": "", "output": "Kept."}],
          r.stdout + r.stderr)

    for fixture, name, wanted in (
            ("predictions-only.json", "predictions only", "Predictions are not used"),
            ("json-min.json", "JSON-MIN export", "export from Label Studio in the JSON format"),
            ("empty-text.json", "value.text []", "fill in the TextArea"),
            ("choices-only.json", "Choices only", "contain only: choices. This converter needs")):
        out.write_text("previous dataset\n")
        r = run(fixture, out)
        check(f"{name}: exit 1, hint matches",
              r.returncode == 1 and wanted in r.stderr and "Traceback" not in r.stderr, r.stderr)
        check(f"{name}: output file left alone", out.read_text() == "previous dataset\n")

    spec = importlib.util.spec_from_file_location("converter", SCRIPT)
    converter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(converter)

    # Fail on the second record, after the first has been written
    out.write_text("previous dataset\n")
    before = sorted(os.listdir(tmp))
    real_dumps = json.dumps
    calls = []

    def failing_dumps(obj):
        calls.append(obj)
        if len(calls) == 2:
            raise OSError("No space left on device")
        return real_dumps(obj)

    converter.json.dumps = failing_dumps
    try:
        converter.convert(str(FIXTURES / "annotated.json"), str(out))
        failed = False
    except OSError:
        failed = True
    finally:
        converter.json.dumps = real_dumps
    check("failure mid-write is raised", failed and len(calls) == 2, str(calls))
    check("failure mid-write keeps the old file", out.read_text() == "previous dataset\n")
    check("failure mid-write leaves no temp file", sorted(os.listdir(tmp)) == before,
          str(os.listdir(tmp)))

    out.chmod(0o640)
    run("annotated.json", out)
    check("existing file keeps its mode", stat.S_IMODE(out.stat().st_mode) == 0o640)

    new = Path(tmp) / "new.jsonl"
    umask = os.umask(0o022)
    run("annotated.json", new)
    os.umask(umask)
    check("new file follows the umask", stat.S_IMODE(new.stat().st_mode) == 0o644)

    link = Path(tmp) / "link.jsonl"
    link.symlink_to(new)
    new.write_text("previous dataset\n")
    run("annotated.json", link)
    check("symlinked output stays a link", link.is_symlink() and len(records(new)) == 2)

    # Root passes every permission check, so there is nothing to refuse
    if os.geteuid() != 0:
        out.write_text("previous dataset\n")
        out.chmod(0o444)
        for name, path in (("file", out), ("symlink to a read-only file", Path(tmp) / "ro.jsonl")):
            if path != out:
                path.symlink_to(out)
            r = run("annotated.json", path)
            check(f"read-only {name} is refused",
                  r.returncode == 1 and "is not writable" in r.stderr
                  and "Traceback" not in r.stderr and out.read_text() == "previous dataset\n",
                  r.stdout + r.stderr)
        out.chmod(0o644)

        locked = Path(tmp) / "locked"
        locked.mkdir()
        (locked / "old.jsonl").write_text("previous dataset\n")
        locked.chmod(0o555)
        for name in ("old.jsonl", "new.jsonl"):
            r = run("annotated.json", locked / name)
            check(f"read-only directory, {name}: clear error",
                  r.returncode == 1 and "needs write access" in r.stderr
                  and "Traceback" not in r.stderr and ".tmp" not in r.stderr, r.stderr)
        check("read-only directory: old file kept",
              (locked / "old.jsonl").read_text() == "previous dataset\n")
        locked.chmod(0o755)

    # The signal arrives while the temporary file is being written
    interrupted = (
        "import importlib.util, json, os, signal, sys\n"
        "spec = importlib.util.spec_from_file_location('converter', sys.argv.pop(1))\n"
        "c = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(c)\n"
        "signum = int(sys.argv.pop(1))\n"
        "c.json.dumps = lambda obj: os.kill(os.getpid(), signum) or ''\n"
        "sys.exit(c.main())\n")
    for sig in (signal.SIGTERM, signal.SIGHUP):
        out.write_text("previous dataset\n")
        before = sorted(os.listdir(tmp))
        r = subprocess.run(
            [sys.executable, "-c", interrupted, str(SCRIPT), str(int(sig)),
             str(FIXTURES / "annotated.json"), str(out)], capture_output=True, text=True)
        check(f"{sig.name} keeps the old file and leaves no temp file",
              r.returncode == 128 + sig and out.read_text() == "previous dataset\n"
              and sorted(os.listdir(tmp)) == before, f"{r.returncode} {os.listdir(tmp)} {r.stderr}")

    # A reader that stops reading blocks the write; one SIGTERM must still end it
    many = Path(tmp) / "many.json"
    many.write_text(json.dumps([
        {"data": {"instruction": "i"}, "annotations": [{"result": [
            {"type": "textarea", "value": {"text": ["x" * 1000]}}]}]}] * 500))
    p = subprocess.Popen([sys.executable, str(SCRIPT), str(many), "/dev/stdout"],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
    p.stdout.read(1)
    time.sleep(0.5)
    p.send_signal(signal.SIGTERM)
    try:
        code = p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()
        code = p.wait()
    p.stdout.close()
    check("one SIGTERM ends a write to a blocked pipe", code == -signal.SIGTERM, str(code))

    converter.convert(str(FIXTURES / "annotated.json"), str(out))
    check("signal handlers are restored after writing a file",
          all(signal.getsignal(s) == signal.SIG_DFL for s in (signal.SIGTERM, signal.SIGHUP)))

    r = run("annotated.json", Path("/dev/null"))
    check("a device is written directly", r.returncode == 0, r.stderr)

sys.exit(1 if failures else 0)
