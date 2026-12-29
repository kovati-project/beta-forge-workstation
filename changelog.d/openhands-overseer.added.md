- OpenHands overseer (#276, #291), opt-in and off by default: a token-protected service
  (`openhands-overseer`, compose profile `overseer`) that runs OpenHands tasks one at a
  time and flags them for review, by you or Claude Code through its API, or by Claude on
  Amazon Bedrock when `OVERSEER_SUPERVISOR=bedrock` (what it reviews is then sent to AWS,
  after values that look like credentials are redacted; best effort). A decision names
  the digest it is based on, so it never approves activity the reviewer has not seen.
  Without `OVERSEER_API_TOKEN` in `docker/.env` no container is built or started, and the
  Dashboard and Tools pages do not list it. See
  [docs/runbooks/openhands-overseer.md](docs/runbooks/openhands-overseer.md).
- How the overseer runs tasks (#276): one at a time in submission order, since every
  conversation shares `/workspace`; time spent queued does not count against the runtime
  limit. When OpenHands is unavailable while a task's conversation starts (no connection,
  timeout, 5xx, 429), it retries with exponential backoff (10 s doubling, at most 6
  attempts or 20 minutes) and the task stays `queued`; a 4xx fails the task at once. While
  a task is watched, OpenHands errors are retried, and the task fails after 5 failed polls
  in a row. After a restart it rebuilds a run from the conversation's events and restores
  settings that an escalation had swapped.
- Setup and checks of the overseer (#291): `init-secrets.sh --ensure-overseer-token` adds
  `OVERSEER_API_TOKEN` to `docker/.env` when it is missing or empty, and never replaces or
  prints one; `deploy-phase11.sh` then starts it, says why when it skips it, and fails
  when a started overseer does not become healthy or its doctor reports a failure. Once
  set up, `start-all.sh` starts it again after a reboot and `update.sh` rebuilds it when
  its code changes. `healthcheck.sh` and `validate-phase11.sh` count a stopped or
  unhealthy overseer as a failure when its token is set; without a token they only say it
  is not running.
