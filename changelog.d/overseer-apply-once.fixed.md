- OpenHands overseer: a restart while a message is being sent to the agent no longer
  sends it twice. The message is recorded first and looked for in the conversation
  afterwards, and the steer count matches what was sent.
- OpenHands overseer: when a message or an escalation does not get through, the same
  review is no longer bought up to five times: the decision is kept and tried again with a
  backoff. A refusal such as a 400 is not tried again, and if the agent cannot go on
  without the message, the task ends at once with that reason.
- OpenHands overseer: a kill while a task was ending no longer leaves a second `end`
  record; the record and the final status are written together.
- OpenHands overseer: a kill just after a conversation started no longer leaves it unknown.
  With a damaged database, a conversation that could not be stopped and the local model
  settings are still tried again.
- OpenHands overseer: a pause that a message has ended is over even if that cannot be
  recorded yet; a short database failure no longer pauses a healthy agent when
  `OVERSEER_REVIEW_SECONDS` is long; and a review that fails as its task is ended still
  makes the next queued task wait for the reviewing model.
