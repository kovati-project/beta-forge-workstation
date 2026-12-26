- `scripts/host-consolidate-checkouts.sh --apply` keeps an old copy of the repo that a
  container (running or stopped) or a Docker volume uses, says which one, and exits 1.
  It listed such containers but deleted the copy anyway. If that can't be checked, it
  removes nothing. A link listed with a slash at the end no longer gets its target
  emptied.
