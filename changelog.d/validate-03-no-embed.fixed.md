- Phase 3 check: when the Loadout Manager does not say what should run, pair B
  on its own (also as part of `image-studio`) is no longer reported as not ready
  for lacking `vllm-embed`, which does not fit on the GPU beside it.
  `inference-4gpu-large` cannot be recognised that way and is still reported.
