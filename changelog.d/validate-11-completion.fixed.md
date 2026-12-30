- `validate-phase11.sh` could end "Phase 11 READY" while the coding model failed
  every completion request: a failed request was only a warning ("might be
  loading model"), and a page with a success status passed when it contained the
  word "return" (error statuses did not). When the server lists the model, a
  request with no answer in 60 s, an HTTP error, a dropped connection or an
  answer that is not a completion now fails the check and says what came back. A
  completion without the expected "return", an empty one too, is a warning. When
  the model is not listed, which already fails, no request is sent.
