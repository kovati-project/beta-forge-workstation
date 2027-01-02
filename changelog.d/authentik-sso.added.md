- Grafana, Langfuse and Open WebUI can offer "Sign in with Authentik" (#1150). It stays
  off until you run `bash scripts/setup-sso.sh grafana langfuse open-webui`, which makes
  the client secrets and the Authentik providers; the password logins stay. Match your
  email addresses first: docs/runbooks/authentik-https.md, "Single sign-on for the apps".
  MinIO, n8n and Dify keep their own login (the runbook says why). The next update
  recreates the grafana and langfuse containers once, also without single sign-on.
