- Resources, Monitor and Expose, and the logs on a service card, no longer say "Loading" for ever
  when the API takes a request and never answers: they say that there was no answer after 30
  seconds, 90 for what is read through Docker, 210 for traces filtered by latency, and 5 minutes
  for log downloads and for scans of models, storage and vector collections. When Caddy or `wg`
  does not answer, the API now says so after 15 seconds instead of 180.
