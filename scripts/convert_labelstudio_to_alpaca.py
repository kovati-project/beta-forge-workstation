#!/usr/bin/env python3
"""Convert a Label Studio JSON export to Alpaca JSONL for Axolotl.

Each task needs an annotation with textarea text (the output) and an
instruction: its own data.instruction, else --default-instruction (for
templates without one, such as Image Captioning).

A task with several annotations gives one record: the first annotation, in
export order, that is not cancelled (skipped in the UI) and has textarea text
wins; the others are ignored. Predictions are not used.

Exits 1, without touching the output file, when no record is produced. The
output file is replaced in one step, so a failed run leaves it as it was. That
needs write access to its directory; a read-only output file is not replaced.
"""
import argparse
import contextlib
import json
import os
import signal
import stat
import sys
import tempfile


class OutputError(Exception):
    """The output file cannot be written; the message is for the user."""


@contextlib.contextmanager
def exit_on_signals():
    """Turn SIGTERM and SIGHUP into SystemExit, so cleanup handlers run.

    An ignored signal (nohup) stays ignored. The old handlers are put back.
    """
    previous = {}
    try:
        for sig in (signal.SIGTERM, signal.SIGHUP):
            if signal.getsignal(sig) == signal.SIG_DFL:
                previous[sig] = signal.signal(
                    sig, lambda signum, _frame: sys.exit(128 + signum))
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def textarea_text(annotation: dict) -> str:
    """Return the annotation's textarea text, or "" if it has none."""
    text = ""
    for r in annotation.get("result", []):
        if r.get("type") == "textarea" and r["value"]["text"] and r["value"]["text"][0]:
            text = r["value"]["text"][0]
    return text


def write_jsonl(records: list, output_path: str) -> None:
    """Write one record per line, replacing output_path only once all are written.

    An existing file keeps its permissions; a symlink keeps pointing at its
    target, which is what gets replaced. A pipe or device is written directly.
    Raises OutputError for a read-only file or a directory that refuses the write.
    """
    try:
        mode = os.stat(output_path).st_mode
    except FileNotFoundError:
        umask = os.umask(0)
        os.umask(umask)
        mode = stat.S_IFREG | (0o666 & ~umask)
    else:
        # os.replace() would get past a read-only file
        if not os.access(output_path, os.W_OK):
            raise OutputError(f"{output_path} is not writable; left as it was.")
    if not stat.S_ISREG(mode):
        with open(output_path, "w") as f:
            for r in records:
                f.write(json.dumps(r) + "\n")
        return

    target = os.path.realpath(output_path)
    directory = os.path.dirname(target)
    refused = (f"cannot write {output_path}: the output directory {directory} "
               "needs write access")
    # Only here: a signal during a blocked pipe write must keep killing the process
    with exit_on_signals():
        try:
            fd, tmp_path = tempfile.mkstemp(dir=directory,
                                            prefix=os.path.basename(target) + ".", suffix=".tmp")
        except OSError as e:
            raise OutputError(f"{refused} ({e.strerror}).") from e
        try:
            with os.fdopen(fd, "w") as f:
                for r in records:
                    f.write(json.dumps(r) + "\n")
                f.flush()
                os.fchmod(f.fileno(), stat.S_IMODE(mode))
                os.fsync(f.fileno())
            try:
                os.replace(tmp_path, target)
            except PermissionError as e:
                raise OutputError(f"{refused} ({e.strerror}).") from e
        except BaseException:
            os.unlink(tmp_path)
            raise


def no_records_hint(tasks: list, skipped: dict) -> str:
    """Say what to do about an export that gave no record, from what is in it."""
    if skipped["no instruction"]:
        return ('The tasks have no data.instruction: pass --default-instruction '
                '"Describe this image."')
    if not tasks:
        return "The export holds no tasks."
    if not any("annotations" in t for t in tasks):
        return ('The tasks have no "annotations" key (a JSON-MIN export looks like this): '
                "export from Label Studio in the JSON format.")
    if skipped["no textarea text"]:
        types = {r.get("type", "unknown")
                 for t in tasks for a in t.get("annotations") or []
                 if not a.get("was_cancelled") for r in a.get("result", [])}
        if types and "textarea" not in types:
            return (f"The annotation results contain only: {', '.join(sorted(types))}. "
                    "This converter needs a TextArea in the labeling template.")
        return "No annotation holds text: fill in the TextArea, submit, then export again."
    hint = "No task has a submitted annotation: annotate and submit, then export again."
    if any(t.get("predictions") for t in tasks):
        hint += " Predictions are not used until they are submitted as annotations."
    return hint


def convert(input_path: str, output_path: str, default_instruction: str = "") -> int:
    """Convert a Label Studio JSON export; return the number of records written."""
    with open(input_path) as f:
        tasks = json.load(f)

    records = []
    skipped = {"unannotated": 0, "cancelled": 0, "no instruction": 0, "no textarea text": 0}
    for task in tasks:
        annotations = task.get("annotations") or []
        submitted = [a for a in annotations if not a.get("was_cancelled")]
        if not submitted:
            skipped["cancelled" if annotations else "unannotated"] += 1
            continue

        instruction = task["data"].get("instruction") or default_instruction
        input_text = task["data"].get("input", "")
        # The first submitted annotation that has text wins
        output_text = next(filter(None, map(textarea_text, submitted)), "")

        # Only include complete records
        if not output_text:
            skipped["no textarea text"] += 1
        elif not instruction:
            skipped["no instruction"] += 1
        else:
            records.append({
                "instruction": instruction,
                "input": input_text,
                "output": output_text
            })

    summary = ", ".join(f"{n} {reason}" for reason, n in skipped.items() if n)
    summary = f" (skipped: {summary})" if summary else ""

    if not records:
        print(f"Error: 0 records from {len(tasks)} tasks{summary}; {output_path} not written.",
              file=sys.stderr)
        print(no_records_hint(tasks, skipped), file=sys.stderr)
        return 0

    try:
        write_jsonl(records, output_path)
    except OutputError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 0

    print(f"Converted {len(records)} records → {output_path}{summary}")
    return len(records)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Convert a Label Studio JSON export to Alpaca JSONL.",
        epilog="A task with several annotations gives one record: the first annotation, "
               "in export order, that is not cancelled and has textarea text.")
    parser.add_argument("input", help="Label Studio export (JSON format)")
    parser.add_argument("output", help="Alpaca JSONL file to write")
    parser.add_argument("--default-instruction", default="", metavar="TEXT",
                        help="instruction for tasks without data.instruction "
                             '(captioning exports), e.g. "Describe this image."')
    args = parser.parse_args()
    return 0 if convert(args.input, args.output, args.default_instruction) else 1


if __name__ == "__main__":
    sys.exit(main())
