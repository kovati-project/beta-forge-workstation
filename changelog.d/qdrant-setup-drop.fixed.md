- `scripts/setup-qdrant.py` exits 3 with a short message when Qdrant goes away after the
  first check. It ended with a traceback and exit status 1, which stands for a missing
  or mismatched collection. An unusable `--url` is refused at once (exit 2), "not
  reachable" gives the reason, and `--help` lists the exit statuses.
