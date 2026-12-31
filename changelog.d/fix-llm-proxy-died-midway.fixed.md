- The LLM address (`http://loadout-manager:8801/v1`, `https://ai.local/v1`): a
  model server that took a request and then closed or reset the connection before
  answering was reported as "not reachable; it may still be starting", with
  `Retry-After: 30`. openai-python, and the tools built on it, then sent the same
  generation twice more, 30 seconds apart, and showed the error after a minute.
  If the request itself made vLLM fail (out of memory on a long prompt), it was
  repeated. This is now the 502 `upstream_closed` ("the model server closed the
  connection before answering"), with `x-should-retry: false` and no
  `Retry-After`, so the client shows it at once. While a loadout switch or Stop
  runs, it is what took the server down, so the answer is the 503
  `loadout_switching` with `Retry-After: 30`, as for a new request. A server that was never reached
  (connection refused, or a connect timeout, which was a 504 before) stays the 503
  `model_not_ready` with `Retry-After: 30`.
