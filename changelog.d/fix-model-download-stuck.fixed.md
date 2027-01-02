- Model downloads no longer get stuck on a Hugging Face that does not answer.
  The file list has a time limit (30 s at the start, 120 s in the download) and
  a cancel ends it at once, so a Hub that never answers no longer holds every
  later download, and the folder's delete, until a restart. Within that limit
  a file list answered 429 or 5xx, or cut off by the network, is asked again
  (honouring Retry-After). A cancel also acts at once while a transfer is
  stalled or slow (it waited up to 120 s, and on a slow link for each MiB), and
  a failure that comes with a cancel ends as cancelled, with what is kept, not
  as "Download failed". Progress moves as the bytes arrive. A file list that
  Hugging Face refuses (HTTP 401, 403, 404) or keeps failing (429, 5xx) now
  refuses the download with its reason before it starts (404, 503 or 502),
  without a wrong free-space warning and without a second listing.
