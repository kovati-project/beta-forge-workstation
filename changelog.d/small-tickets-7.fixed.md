- Text LoRA dataset step: checking a local file now reads only its first 1 MiB,
  not the whole file, and a file that cannot be read gets a message. A first
  line longer than 1 MiB is reported as too long to check.
- Settings > Configuration: the "Failed to save" message now goes away when you
  cancel the edit (Cancel or Escape). It stays when the value may have been
  saved, for example saved but not applied. The "Saved" label of one setting is
  no longer cleared early by the save made before it.
