- An NVIDIA driver that hangs no longer takes the whole dashboard down. The GPU
  cards say "the NVIDIA driver does not answer", every other page and `/health` go on
  working, and the readings come back by themselves when the driver answers again.
- Loadouts: while the driver hangs, a switch is refused with that reason after at
  most 20 seconds, and the running loadout stays up. A driver that starts to hang
  later, when the old loadout is already stopped, ends the switch with an error; it no
  longer stays at "checking VRAM".
