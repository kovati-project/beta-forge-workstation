- `scripts/host-consolidate-checkouts.sh --apply` keeps an old copy of the repo that a
  container uses, running or stopped, says which one, and exits 1. It listed such
  containers but deleted the copy anyway. Without an answer from Docker it removes
  nothing.
