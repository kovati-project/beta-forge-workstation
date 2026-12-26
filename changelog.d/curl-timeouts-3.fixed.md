- `start-all.sh`, the phase 11 scripts and the security audit no longer hang when a
  service accepts a connection and never answers: every `curl` call in the scripts
  (except `scripts/archive`) now has a time limit. `deploy-phase11.sh` also says when it could not read
  OpenHands' saved settings.
- `validate-phase11.sh` says so when a vLLM port gives no model list. It could
  print nothing before.
