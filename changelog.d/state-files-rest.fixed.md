- The backup copies of the custom loadouts and of an old assistant config, and a
  newly created WireGuard key, are now written to disk at once, so a power cut
  just after no longer leaves them empty. A backup of the custom loadouts that
  cannot be written leaves the previous one whole.
- A switch schedule or alert routing change that cannot be saved because the disk
  is full (or over quota) now says so.
