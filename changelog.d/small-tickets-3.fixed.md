- Admin > Users: when Authentik does not answer a save, delete, promote or demote
  in time, the message no longer says it is unreachable. It says that it is not
  known whether the change was made, and the list is read again.
- Storage: the size of a directory counts each file once, so the Hugging Face
  cache no longer shows at twice its size. A MinIO that hangs now shows as
  unavailable after a few seconds instead of holding the page.
