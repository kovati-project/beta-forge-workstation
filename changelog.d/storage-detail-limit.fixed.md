- Resources > Storage > a MinIO bucket no longer draws every object, which could freeze the tab.
  The page shows the largest 500, says how many there are in all, and shows the bucket's total
  size. `GET /api/storage/detail?type=minio` sends at most 500 `items`; `meta.object_count`
  still counts every object, and `meta.total_size_bytes` and `meta.total_size_human` are new.
