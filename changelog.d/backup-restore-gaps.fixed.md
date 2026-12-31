- The command in `MANIFEST.txt` that loads a database dump now works when the database is not
  there yet. It checks every database of the server, not only one, and loads nothing while any
  of them has tables or cannot be read.
- The checkpoint archive of `scripts/backup.sh` also keeps the folders of the recent files, empty
  folders and links, with their owners and modes, so that a restored run folder can be written by
  its user again. Older checkpoint files are still left out. The restore command now has
  `--keep-directory-symlink`, so a folder there that is a symlink now stays one.
- `MANIFEST.txt` records the commit of the checkout that made the run, whether tracked files
  were changed, and what `update.sh` last applied when that differs. The restore guide picks the
  commit from there. Where it cannot be read (no `git`, no checkout, as with a backup started
  from the UI) it says `unknown`.
