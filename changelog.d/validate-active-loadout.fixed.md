- `validate-phase03.sh` and `validate-phase05.sh` failed on a healthy host whose
  active loadout does not run `vllm-4gpu` or `vllm-embed`. They now check what the
  active loadout expects, including its other `vllm-*` services (by container
  health), and fail during a loadout switch. When the Loadout Manager
  does not say what should run, they check the default services as before.
  `validate-phase03.sh` also fails now when the loadout has vLLM pair A and it is
  not running.
