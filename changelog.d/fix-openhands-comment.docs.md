- OpenHands: `compose.codegen.yml` and the stable LLM endpoint runbook no longer say
  that the model and base URL fill in OpenHands' saved settings on the first start.
  OpenHands 0.59 does not: save its settings once in the UI (or save anything and run
  `deploy-phase11.sh`), and the script syncs model and base URL from then on.
