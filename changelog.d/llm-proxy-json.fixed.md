- The stable LLM endpoint answers a request body that is nested too deeply to
  read with 400 `invalid_json` instead of an internal error.
- A wrong or missing API key on `https://ai.local/v1` now names the key a LAN
  client needs (`LLM_PROXY_LAN_API_KEY`, or `LLM_PROXY_API_KEY` when only that
  one is set).
