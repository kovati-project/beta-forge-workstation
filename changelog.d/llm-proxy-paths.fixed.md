- The stable LLM endpoint (`/v1` on port 8801 and `https://ai.local/v1`) now
  accepts only plain /v1 paths when it forwards a request; any other path gets a
  404 (`not_found`) in the OpenAI error format.
