- Alert emails: when the mail server refuses some of the recipients, the last result is
  now a failure with the number of recipients not reached, not a success. Temporary
  refusals are tried again, only for the recipients that don't have the mail yet.
  A mail that was accepted is no longer sent again after an odd answer to QUIT, and an
  address listed twice in `ALERT_EMAIL_TO` gets one mail.
