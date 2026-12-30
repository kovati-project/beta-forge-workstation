- A MinIO that hangs holds up the storage summary and the bucket list for 10 seconds instead of 30.
  The details of one bucket can still take 30.
- When Qdrant's address answers with something that is not Qdrant's answer, the collection list, search, delete
  and storage pages say "Qdrant returned an invalid response". Before, that could read as "no collections", as a
  finished delete, as "collection not found" or as an error without a cause. An unknown number of points is no
  longer shown as 0.
