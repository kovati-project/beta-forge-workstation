- Settings > Auth: Authentik counts as running only when the answer is its own. A proxy's or another
  server's page counted as Authentik, and a running Authentik, which wants a token at the address
  asked before, could show as stopped. When it is not running, the page says why.
- Admin: a running Authentik is no longer reported as not ready (the check wanted HTTP 204,
  Authentik answers 200), and a proxy's page is not taken for it.
