- Settings > Secrets: Rotate and Rotate All are now refused as "Busy", with nothing changed, while
  an image update, a rollback, a config update, an Operations restart, a start or stop of a GPU
  service from Tools or an automatic whisper restart is running, and the message says which. Before,
  a rotation could start in the middle of one and recreate containers underneath it.
