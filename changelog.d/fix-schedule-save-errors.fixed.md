- Adding or deleting a scheduled loadout switch now fails with an error when the
  schedule file cannot be written. Before, it reported success, and after a
  restart the new entry was gone, or the deleted one was back and ran again.
- A scheduled switch that hits an error when it comes due is now shown as
  failed in `GET /schedule`, and the other entries due at that time still run.
- The Traces page now says that Langfuse gave no list of traces (for example
  while it is starting) instead of failing with an internal error.
