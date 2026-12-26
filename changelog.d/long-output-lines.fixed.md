- A line of more than 64 KiB in the output of an image pull no longer ends the job: a stack update
  stopped there and pulled no further stack, and the setup wizard stopped that pull and reported it as
  failed (`ValueError`). Such a line is now shown cut short, marked `[line too long, cut]`.
- `start-all.sh` (a loadout switch that failed) and `update-system.sh` (a stop that failed) show the
  loadout manager's whole error. It was cut at its first double quote and ended in a backslash.
