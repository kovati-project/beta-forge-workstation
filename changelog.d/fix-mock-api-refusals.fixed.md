- The UI's mock API (`ui/tools/mock-api`) refuses as the loadout-manager API
  does, with its status and message: 404 for an unknown service, loadout,
  model, bucket or collection; 409 for a GPU service started, stopped or
  restarted outside its loadout, an opted-out or log-only service, a system
  service stopped and a second switch while one runs; 422 for an
  out-of-range `limit`; and, with `role: 'user'`, 403 on admin routes. UI
  tests no longer pass against requests the real API would refuse.
  `loadout-manager/tests/test_mock_api_refusals.py` compares a set of these
  with the API's answers.
