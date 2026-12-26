- CI runs the tests of the LLM API route (`https://ai.local/v1`) against a real Caddy. They were always skipped, because
  the only job with a Caddy binary did not list them.
