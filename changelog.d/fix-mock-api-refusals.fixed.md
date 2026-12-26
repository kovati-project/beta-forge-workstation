- The UI's mock API (`ui/tools/mock-api`) now refuses many requests as the
  loadout-manager API does, with the same status and message:
  - 404 for an unknown service (start, stop, logs, restart), loadout
    (activate, edit, delete), vLLM model, bucket or Qdrant collection;
  - 403 for editing or deleting a built-in loadout, and on admin routes
    with the new `role: 'user'` option;
  - 409 for a GPU service started or stopped outside the active loadout,
    any restart of a GPU service, an opted-out or log-only service, a
    system service stopped, a second switch, and a restart during a
    switch;
  - 422 for an out-of-range `limit`.

  Options set the state that a request depends on (`activeProfile`,
  `disabledServices`, `switching`, `role`; see `ui/README.md`). Other
  refusals of the API are not copied yet.
  `loadout-manager/tests/test_mock_api_refusals.py` compares a set of the
  copied ones with the API's answers.
