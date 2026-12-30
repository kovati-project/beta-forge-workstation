- The LLM address (`http://loadout-manager:8801/v1`, `https://ai.local/v1`):
  looking up which models the servers serve could stay stuck until a restart of
  loadout-manager. Each server is now asked once at a time, no connection is kept
  for a later lookup, and a lookup gives up after 6 seconds at the latest.
- A request that names a model by its real name, and `GET /v1/models/<id>`, no
  longer wait for another server of the loadout that does not answer. `GET
  /v1/models` waits only half a second for the other servers once the chat model's
  has answered. A slower server's models are missing from that answer; they are in
  the next one if the list is asked for again within about 10 seconds of the
  server answering, so a client that asks less often does not see them in the
  list. Naming such a model still works.
