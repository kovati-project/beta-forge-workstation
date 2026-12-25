#!/usr/bin/env python3
"""Convert a Label Studio JSON export to Alpaca JSONL for Axolotl.

Each task needs an annotation with textarea text (the output) and an
instruction: its own data.instruction, else --default-instruction (for
templates without one, such as Image Captioning).

Exits 1, without touching the output file, when no record is produced.
"""
import argparse
import json
import sys


def convert(input_path: str, output_path: str, default_instruction: str = "") -> int:
    """Convert a Label Studio JSON export; return the number of records written."""
    with open(input_path) as f:
        tasks = json.load(f)

    records = []
    skipped = {"unannotated": 0, "cancelled": 0, "no instruction": 0, "no textarea text": 0}
    for task in tasks:
        annotations = task.get("annotations") or []
        ann = next((a for a in annotations if not a.get("was_cancelled")), None)
        if ann is None:
            skipped["cancelled" if annotations else "unannotated"] += 1
            continue

        instruction = task["data"].get("instruction") or default_instruction
        input_text = task["data"].get("input", "")
        output_text = ""

        # Extract text from annotation results
        for r in ann.get("result", []):
            if r.get("type") == "textarea" and r["value"]["text"]:
                output_text = r["value"]["text"][0]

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
        if skipped["no instruction"]:
            print("The tasks have no data.instruction: pass --default-instruction "
                  '"Describe this image."', file=sys.stderr)
        else:
            print("Export from Label Studio in the JSON format (not JSON-MIN or CSV) "
                  "after annotating the tasks.", file=sys.stderr)
        return 0

    # Write JSONL format (one record per line)
    with open(output_path, "w") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")

    print(f"Converted {len(records)} records → {output_path}{summary}")
    return len(records)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Convert a Label Studio JSON export to Alpaca JSONL.")
    parser.add_argument("input", help="Label Studio export (JSON format)")
    parser.add_argument("output", help="Alpaca JSONL file to write")
    parser.add_argument("--default-instruction", default="", metavar="TEXT",
                        help="instruction for tasks without data.instruction "
                             '(captioning exports), e.g. "Describe this image."')
    args = parser.parse_args()
    return 0 if convert(args.input, args.output, args.default_instruction) else 1


if __name__ == "__main__":
    sys.exit(main())
