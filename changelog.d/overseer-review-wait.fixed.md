- The OpenHands overseer no longer waits on the reviewing model in Bedrock mode: a
  review runs beside the watching, so the runtime limit, new events, `stop` and an
  operator's decision take effect at once, and a review ends after 10 minutes at most.
  An outage no longer fails one queued task after another or leaves the agent working
  unreviewed: after 15 minutes (at once after a flagged command) the agent is paused
  until a review works, for at most 45 minutes, and queued tasks wait.
  `OVERSEER_MAX_REVIEWS` now counts every request that may have cost something, failed
  ones included.
