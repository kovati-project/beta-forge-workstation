- `validate-phase11.sh` checked a chat model only on `vllm-4gpu`, so with another
  loadout (the Huihui ones, the pair loadouts, image-studio) it could end "Phase
  11 READY" while the chat model was broken. It now asks the active loadout's chat
  model for one completion through the stable address (`kovati-chat`) and fails
  when the model does not complete, is not ready yet, or cannot be asked. Right
  after a loadout switch, run it again once the model has loaded. A chat server
  listed in `DISABLED_SERVICES` is still asked while it runs.
- `validate-phase11.sh` also fails when a vLLM chat server other than `vllm-4gpu`
  runs while no loadout is active: it cannot be checked through the stable address.
  Activate a loadout, or stop the container. (`vllm-4gpu` is checked directly.)
- With the Loadout Manager not answering, `validate-phase11.sh` no longer reports
  `vllm-4gpu` as broken while another vLLM chat server is running. It fails once,
  saying that the chat model could not be checked.
