- Alert emails: when the mail server refuses some of the recipients, the last result is
  now a failure with the number of recipients not reached, not a success. Temporary
  refusals are tried again, only for the recipients that don't have the mail yet.
