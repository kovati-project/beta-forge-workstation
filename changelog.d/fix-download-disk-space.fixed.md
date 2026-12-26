- Models: a Hugging Face download checks the free disk space before it starts.
  When the files still to fetch, plus a margin (2 GiB, or 5% of a larger
  download), do not fit on the model disk, the API refuses with 507 and says
  how many GiB are needed and how many are free; the Models page shows that
  message. When the size or the free space cannot be determined, the download
  starts anyway and its `warnings` say the check was skipped.
