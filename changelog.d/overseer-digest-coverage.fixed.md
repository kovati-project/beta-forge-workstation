- The OpenHands overseer's digest shows every command, and what does not fit comes in the
  next review, which is due at once. Outputs and then thoughts are cut short first, and a
  command is shown up to 8,000 characters; a longer one is flagged. `done` is taken on a
  digest that reaches the newest activity, and the digest says when it does not
  (`log_stops_short`).
- The OpenHands overseer masks more ways of writing a credential: `.netrc` lines, a token
  as the user name in a URL, cookies, `redis-cli -a`, `pass:`, a password piped to
  `--password-stdin`, YAML block values and `Authorization: token`. This is still best
  effort, not a guarantee.
