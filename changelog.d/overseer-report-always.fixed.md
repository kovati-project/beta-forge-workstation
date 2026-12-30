- OpenHands overseer: every run that ends has a report, also one ended by a limit, a
  failure or `stop`, with why it ended, the last review, the steers, the flagged commands
  and, when OpenHands gives them within a few seconds, the changed files and diffs.
  Before, only `done`, `stop` as a decision and a pause had one. `done` and `stop` no
  longer fail when the report cannot be read.
- OpenHands overseer: OpenHands cannot list the changed files while the agent's command
  runs, so a report on an agent stopped while busy shows the list an earlier review was
  given, marked as older. A conversation known to be closed is not asked. Commands run
  between the last poll and the stop are flagged in the report too, or it says they may be
  missing. Long names, reasons and notes are shortened and no longer crowd out the diffs.
- OpenHands overseer: a list of changed files that could not be read is no longer shown,
  in reports, digests or to the reviewing model, as "none".
- OpenHands overseer: the list of flagged commands a reviewer gets is limited to 30 entries
  and 6,000 characters. Repeats are counted, and what is not listed is counted by reason.
- OpenHands overseer: when a task gives up starting a conversation while an earlier one
  could not be stopped, the overseer keeps trying to stop it. Before, it could work on
  until the next task or a restart.
