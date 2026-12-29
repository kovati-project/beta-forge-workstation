- The Monitor's history graphs, the alert history and the services notice now
  say "You may be signed out" when the sign-in has expired, the server's reason
  for an error answer, and "unreachable" only when there was no answer.
- A 200 answer that is not JSON (and not the sign-in page after a redirect) now
  reads "The API answered with something that isn't JSON" instead of
  "unreachable", wherever a background read reports its failure.
- The API's own 401, as when the UI is opened directly on port 8800 with sign-in
  required, no longer says "Reload the page to sign in", which leads nowhere
  there: it says the API refused the request as not signed in, with the API's
  reason (use https://ai.local/loadout/ or an API key).
