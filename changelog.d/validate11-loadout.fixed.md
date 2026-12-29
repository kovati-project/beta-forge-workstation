- `validate-phase11.sh` failed on a healthy host whose active loadout does not
  run `vllm-4gpu` or `vllm-embed`, and so did `deploy-all.sh --validate`. It now
  checks the two services the active loadout expects, as `validate-phase03.sh`
  does, and fails during a loadout switch. When the Loadout Manager does not say
  what should run, it checks both as before, but not `vllm-4gpu` while vLLM pair A
  uses its GPUs.
