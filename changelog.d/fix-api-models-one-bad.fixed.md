- Models: one bad entry in the vLLM model folder (a link to itself, a broken
  link, a folder that cannot be read) no longer breaks the model lists with an
  error 500. The rest is listed, and the Models page names what was left out
  and why. The same goes for a folder under the models or checkpoints root
  that cannot be read, which used to leave the list empty without a word.
- Models: when the vLLM model folder itself cannot be read, the model lists,
  download, load, register and delete answer with a clear message instead of
  error 500. Registering a model in a folder that cannot be read says so,
  instead of "Not found".
- Models: a download for which Hugging Face lists no files (an empty answer)
  now fails with a message saying so, and leaves no empty folder. It used to
  end as done at 100 % with nothing downloaded. A failed download now removes
  only a folder it made itself that holds nothing else: a folder that was
  there before, or one with other files in it, is kept.
