- `scripts/setup-qdrant.py` exits 3 with a short message when Qdrant goes away after the
  first check, as its help says. It ended with a traceback and exit status 1, which
  stands for a missing or mismatched collection.
