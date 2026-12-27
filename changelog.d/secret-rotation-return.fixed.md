- Settings keeps a secret rotation that is still running when you go to another page of the
  UI and come back: its button stays busy and no other rotation can be started. How each
  rotation ended, and the commands to recreate a database by hand, stay under Secrets until
  you dismiss them. Reloading the browser page still clears them.
- Settings > Secrets says "may or may not have been done" when it cannot tell how a rotation
  ended, opens the whole list when a row past the first eight reads "Not every service
  confirmed recreated", and reports a rotation that worked.
