- CI: the shell tests run in four jobs side by side instead of one job that took up to 29 of its
  30 minutes. Every step still runs; each job has a `timeout-minutes` of 20.
