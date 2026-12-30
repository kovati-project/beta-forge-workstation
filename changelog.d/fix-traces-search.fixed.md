- Monitor > LLM traces: a latency filter searches only the newest 2000 traces. When
  that ended the search before a page was full, the panel said "No traces found"
  (or "10+" with Next off) although older traces were never searched. It now says
  "No match in the newest 2000 traces" and counts the matches it found, from the
  new `searched_only_newest` of `GET /api/traces`.
- `GET /api/traces` stops reading Langfuse's pages when the caller has gone: a
  latency filter changed while typing left each older search running, up to 20
  pages.
- One trace with a field nested a few hundred levels deep made `GET /api/traces`
  answer 500 for the whole page (or, many thousands of levels down, "may still be
  starting"). A field nested more than 32 levels deep is now replaced by a short
  note, and the other fields and traces are answered as they are.
- Monitor > LLM traces: a row of a trace from another day shows its date, not only
  its time of day, and metadata that is a text is shown as that text, not split
  into its letters.
