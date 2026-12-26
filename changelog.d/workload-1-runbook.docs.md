- `configs/workload-1/runbook.md` (system smoke test) is rewritten: it started with an
  `ollama` container that no longer exists, and started training beside a running loadout.
  Each part now uses its loadout, the sample data never overwrites a real `train.jsonl`,
  and the last steps restore what was active before.
