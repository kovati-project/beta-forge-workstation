- CI now checks the Python code with ruff (rules in `ruff.toml`): unused and
  undefined names, code that fails when it runs, and a few well-known traps. The
  unused imports and variables it found are removed. A new test reports two tests
  of one name in a file, where only the last one would run.
- `scripts/whisper-realtime.py` now says how to install `websockets` when it is
  missing, instead of stopping with a traceback.
