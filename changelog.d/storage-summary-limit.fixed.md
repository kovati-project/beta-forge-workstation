- **One slow or stuck service no longer takes the Storage page down.** MinIO, Qdrant and
  PostgreSQL each have a time limit of their own (120, 60 and 30 seconds, all well inside
  the 300 seconds the page waits), also when an answer arrives a byte at a time. What was
  read by then is shown. A bucket or collection that was not read says so and shows a dash,
  not 0; a service of which nothing could be read is marked unavailable, and the rest of
  the page is there. A MinIO that needs more than 120 seconds to list all its objects now
  shows partial counts, marked as such.
- Qdrant is asked about eight collections at a time, and no longer about the rest once
  sixteen requests in a row have had no answer. A bucket listing that fails partway says that
  its counts are incomplete.
- Closing or reloading the browser tab while the Storage page loads now stops the reading
  behind it, and asking again while one runs waits for that one instead of starting another.
