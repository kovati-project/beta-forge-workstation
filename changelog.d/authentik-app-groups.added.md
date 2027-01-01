- The Authentik groups now decide who can open which app (#1153): **User** opens Open WebUI,
  **Developer** also the tools, **Administrator** everything, MinIO and Prometheus included,
  and someone in no group nothing. `authentik Admins` can always open everything. One rule
  covers the tile, the app's address and **Sign in with Authentik**; change it under
  **Application entitlements** of the forward auth application. Someone without access gets
  a page naming the group it takes. API keys and webhooks work as before
  (docs/runbooks/authentik-https.md, "Who can open which app").
