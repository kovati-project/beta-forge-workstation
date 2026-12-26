- `deploy-all.sh --validate` skipped a phase without a word when its validate script was missing, and reported success.
  It now names the phase and exits 1. It also says that phase 14 has no validate script.
