- Settings > Secrets: when Docker does not answer, Rotate and Rotate All are now refused with a
  message saying so, and nothing is changed. Before, secrets without a database role were still
  rewritten in `docker/.env` while their containers kept the old value.
