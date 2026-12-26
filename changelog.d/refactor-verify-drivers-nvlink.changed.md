- `configs/drivers/verify-drivers.sh` check [5] runs `scripts/check-nvlink.sh` instead of
  carrying its own NVLink link count, so the two can no longer drift apart. A down link,
  an unreadable link status or a GPU list nvidia-smi cannot give still fails the check and
  the script (exit 1). The per-GPU lines are now check-nvlink.sh's, under one PASS or FAIL
  line, and the GPUs checked are the ones nvidia-smi lists rather than always 0-3. Run from a
  copy without `scripts/check-nvlink.sh` beside it, check [5] fails and names the missing file.
