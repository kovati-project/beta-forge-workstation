- When a client of the model address (`/v1`: n8n, Dify, OpenHands, desktop
  clients) gives up or times out before the model server has started to answer,
  the request to the model server is now closed, so that it can stop generating.
  Before, that request stayed open until the answer was complete, or until
  `LLM_PROXY_READ_TIMEOUT` (600 s by default) ran out.
