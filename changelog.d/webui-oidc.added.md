- Open WebUI can optionally use single sign-on through Authentik (native OIDC, #452).
  Off by default: with no `WEBUI_OIDC_*` key in `docker/.env` the compose service is
  unchanged, so an update does not recreate it. To opt in, follow "Open WebUI single
  sign-on" in `docs/runbooks/authentik-https.md`; the password login stays. Not yet
  tried with a real sign-in.
