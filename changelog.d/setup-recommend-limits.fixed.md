- The setup wizard no longer recommends a loadout the GPUs are too small for.
  Four 8 GiB cards were offered `inference-4gpu`; they are now offered `idle`.
  The cards of `inference-4gpu` and the two pair loadouts say what memory each
  GPU needs and what was found.
- The setup wizard's recommendation and its "Cannot start here" notes leave out
  the services in `DISABLED_SERVICES`, as activation does. With `vllm-embed`
  listed there, `inference-pair-a` no longer needs GPU 1.
- The setup wizard no longer recommends a loadout whose model server is listed
  in `DISABLED_SERVICES`, which would start without a model.
