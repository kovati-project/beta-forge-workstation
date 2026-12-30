- Models: a download cancelled before anything was downloaded into its new
  folder now removes only what it made itself. An empty folder or an empty
  `.incomplete` file that someone else put in under the name of one of the
  repo's files is kept (it was removed). An empty repo file it had already
  fetched (such as an empty `__init__.py`) goes with the folder, which used
  to be kept with the message that it held files the download did not write.
- Models: the message of such a cancel no longer says twice that the folder
  is listed under Incomplete downloads.
