- **#1153 (who can open which app).** A person now needs a group to open an app. In this order:
  - Put everyone who is to keep access into **User**, **Developer** or **Administrator**
    (members of `authentik Admins` need none).
  - `bash scripts/update.sh`, then `sudo bash scripts/deploy-phase13.sh`: it sets the
    rules up in Authentik and installs the new Caddyfile. Read its `access:` lines; an
    application with bindings of its own keeps them and is named there.
  - Whoever is signed in signs out once (`https://ai.local/outpost.goauthentik.io/sign_out`),
    or is refused until the session ends.
