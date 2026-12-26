- Tests now check the fields of thirteen API answers the UI uses: the UI's mock API
  may not send a field the real API does not send, because that hides mistakes from
  the UI tests. A change to one of these answers must update `ui/tests/apiShapes.json`.
