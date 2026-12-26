- The setup wizard recommends only a loadout whose GPUs were all found. A PC
  with two GPUs was offered `inference-pair-a` or `-b`, which need GPUs 0, 1 and
  3 or 1 and 2, so neither could start; it is now offered `idle`. Three GPUs are
  offered `inference-pair-b`, and more than four `inference-4gpu` (both were
  `idle`). A loadout that cannot start on the found GPUs says so on its card.
- The setup and training wizards' step bars are lists that tell a screen reader
  which step is current and which are completed, not only by colour.
- The setup wizard's hardware step no longer shows 56.25 GB/s for every NVLink
  pair: the probe does not measure the speed.
- The setup wizard's hardware step announces a failed GPU detection to screen
  readers.
