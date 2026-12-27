- An alert whose `severity` label is not `info`, `warning` or `critical` (such as
  `page`), or is written in capitals or with spaces around it, is no longer
  dropped from email and webhook notifications without a word: an unknown value is
  sent as critical is. An alert without the label now counts as a warning, also in
  the alert lists, so it is sent under the default floor.
