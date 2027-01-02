- With a loadout that has two chat servers (`inference-huihui-fp8-dual`),
  `validate-phase11.sh` asked only the first one for a completion, so it could end
  "Phase 11 READY" while the second was broken. It now asks every chat server of
  the active loadout, one after the other, and names the one that fails. A server
  that hangs adds up to a minute to the run. In a custom loadout, a server whose
  model names all belong to an earlier server is asked directly, with a warning
  that the stable address does not reach it.
