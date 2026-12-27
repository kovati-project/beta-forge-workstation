- `-h` / `--help` now prints a usage text and does nothing else in the phase 03 to
  07, 09, 10 and 12 deploy scripts (`bash scripts/deploy-phase09.sh --help` used to
  start the deploy), the phase 04 to 07, 09 and 12 validate scripts, the setup,
  storage, backup timer, network, voice model, checkpoint sync and upload staging
  scripts, and `release.sh`. These scripts now refuse an unknown or surplus
  argument with exit 2 before doing anything; most of them used to ignore it.
  `deploy-phase02.sh` refuses it too: a mistyped `--post-reboot` used to start the
  first half of the host setup.
  `sync-checkpoints.sh` still accepts one profile name, and says that it is ignored.
  `stage-hf-upload.sh` exits 2 (was 1) on a wrong number of arguments.
  `release.sh tag --help` and `release.sh changelog --help` used to run the command.
