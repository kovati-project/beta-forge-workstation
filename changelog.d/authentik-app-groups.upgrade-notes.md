- **#1153 (who can open which app).** A person now needs a group to open an app. In this order:
  - Put everyone who is to keep access into **User**, **Developer** or **Administrator**
    (members of `authentik Admins` need none).
  - `bash scripts/update.sh`, then `sudo bash scripts/deploy-phase13.sh`: it sets the
    rules up in Authentik and installs the new Caddyfile. Read its `access:` lines; an
    application with bindings of its own keeps them and is named there.
  - Addresses you opened with the sign-in provider's **Unauthenticated URLs** are refused
    now: those requests carry no groups. For an n8n webhook, a program on the workstation
    uses `http://localhost:5678/webhook/<path>`, a container
    `http://n8n:5678/webhook/<path>`. A caller from another machine needs a route of its own
    in the Caddyfile, written like `handle @dify_hooks` (no sign-in line, the
    `X-Authentik-*` headers removed), and only to something that checks the call itself.
  - Whoever is signed in signs out once (`https://ai.local/outpost.goauthentik.io/sign_out`),
    or is refused until the session ends.
