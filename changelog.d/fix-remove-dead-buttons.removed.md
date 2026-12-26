- UI: the upload zone and file picker on Resources → Datasets and the Re-embed button on
  Resources → Vectors are gone. They called routes the backend does not have
  (`POST /api/storage/upload`, `POST /api/vectors/re-embed`), so they could only fail.
  Copy datasets onto the workstation under `/data/datasets/` (Help → Training).
