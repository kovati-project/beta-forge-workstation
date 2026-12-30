- A MinIO that hangs holds up the storage summary and the bucket list for 5 seconds instead of 30.
- When Qdrant's address answers with something that is not Qdrant's answer, the collection list, search, delete
  and storage pages say "Qdrant returned an invalid response". Before, that could read as "no collections", as a
  finished delete, or as an error without a cause.
