- The command in `MANIFEST.txt` that loads a database dump now works when the database is not
  there yet. It checks every database of the server, not only one, and loads nothing while any
  of them has tables or cannot be read.
