- Caddy sends `X-Content-Type-Options`, `Referrer-Policy` and `X-Frame-Options` on its
  HTTPS sites. A value an app sends itself is kept, and Dify's published web apps can
  still be embedded. Takes effect when the Caddyfile is copied and reloaded
  (`docs/runbooks/caddy-subpaths.md`, "Response headers", which also says how to turn
  one off).
