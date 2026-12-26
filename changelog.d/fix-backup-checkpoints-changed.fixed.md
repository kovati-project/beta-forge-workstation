- Backup: a training checkpoint that is written, or rotated away, while the
  recent-checkpoints archive is made no longer fails the whole backup. Both are
  listed under a new "## Warnings (not a failure)" section of MANIFEST.txt; any
  other tar error still fails the run. A directory archive that changed while
  being read is listed there too.
