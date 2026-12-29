- The restore steps in a backup's `MANIFEST.txt` now begin with the order to follow when more
  than one part is restored: `docker-env`, volumes, directories, databases, then the other
  services. The step that replaces a volume needs a copy of it from the last 24 hours.
