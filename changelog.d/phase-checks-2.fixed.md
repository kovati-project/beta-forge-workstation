- `scripts/deploy-phase10.sh` now waits for cAdvisor (`PHASE10_TIMEOUT`, default 120 seconds)
  and fails, with its log, when it still does not answer. It used to say `cAdvisor
  initializing` and end with `Setup Complete`.
- `scripts/deploy-phase11.sh` now fails, and names the command for the log, when OpenHands does
  not answer and its container is restarting or has exited. It used to end with `Setup
  Complete`. A slow first start is still only a warning.
