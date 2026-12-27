- Settings keeps a secret rotation that is still running when you go to another page of the
  UI and come back: the rotate buttons stay blocked until it ends, or until 11 minutes have
  passed without an answer. How it ended, and the commands to recreate a database by hand,
  are still under Secrets when you come back. A failed or incomplete result stays until you
  dismiss it or a later rotation of that key succeeds; a success or "Busy" message gives way
  to the next rotation of the same key. The commands stay until you dismiss them. Reloading
  the browser page clears all of this.
- Settings > Secrets says "may or may not have been done" when it cannot tell how a rotation
  ended, and "uncertain", not failed, when a database password may have been changed. It
  opens the whole list when a row past the first eight reads "Not every service confirmed
  recreated", and reports a rotation that worked.
