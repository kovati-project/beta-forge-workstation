- Models: a folder in the vLLM model folder that cannot be read (named under
  "left out" on the Models page) can no longer be downloaded into or loaded
  into a slot. A download into it used to fail with error 500, and loading it
  pointed the slot at a folder vLLM could not read; both now say that the
  folder cannot be read, and the slot is left as it was.
- Models: a folder that cannot be read deep down under the models or
  checkpoints root (at the scan's depth limit) is now named under "left out"
  like the others, instead of being left out without a word.
- Models: when a download fails or is cancelled before anything was
  downloaded, the clean-up removes only the download's own files and then
  the folder if it is empty, so anything put into the folder meanwhile
  (also an empty file, an empty folder or a link) is kept. A kept folder
  stays listed under Incomplete downloads, and the error or the cancel
  message says why it was kept and that Delete there removes everything in it.
