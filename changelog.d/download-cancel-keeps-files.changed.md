- Models: cancelling the first download of a model no longer deletes what was downloaded.
  The model stays listed under **Incomplete downloads**: **Resume** carries on from there,
  **Delete** frees the disk space. It takes that space until you delete it. A cancel before
  anything was downloaded leaves no folder, and partly downloaded files are now kept too.
- Models: when a resumed download completes, files an earlier try downloaded that the repo no
  longer has are removed. Other weight or index files the repo does not list are kept, and the
  page names them. When the repo has no whole set of weights to put in their place, the
  resume stops with an error and what was downloaded stays as it is.
