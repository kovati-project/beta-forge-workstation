- A backup started from the UI while Docker hangs ends with a message after 2 minutes, instead of
  staying "running" and refusing every new backup. A backup that has started still has no time limit.
  A helper container that Docker created but never started is removed, and no longer called a running backup.
