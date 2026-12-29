- UI: a background read that fails no longer says "unreachable" when the API did
  answer. The sidebar, the Dashboard's system metrics and activity, the Monitor
  hotspots, its GPU, host, container and alert tiles, and the active alerts show
  the server's reason (or the HTTP status) for an answer with an error, and
  "unreachable" only when there was no answer. When the sign-in has expired (the
  API's 401, or the redirect to the Authentik sign-in) they say "You may be
  signed out. Reload the page to sign in."
