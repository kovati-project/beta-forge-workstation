- The Loadout API no longer opens, or stops starting, when `docker/.env` cannot
  be read (no permission, I/O error, not UTF-8, emptied after it had settings).
  The settings as last read stay in effect; if sign-in was on in them, or the
  file has not been read since start, every request that needs sign-in is
  refused with 503, with or without an API key, until the file is fixed on the
  host
  (`docs/security-api-access.md`, "When docker/.env cannot be read"). The model
  endpoint on `:8801` keeps asking for the keys as last read, and refuses with
  503 if it never read them. A missing file works as before. A host where the
  container could never read `docker/.env` ran without sign-in until now and
  gets 503 after the upgrade.
